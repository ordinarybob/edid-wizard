"""HTTP adapter for persistent installations and their recorded owners."""

from __future__ import annotations

import inspect
import os
import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any

from flask import Flask, Response, abort, g, jsonify, request
from werkzeug.exceptions import HTTPException

from .. import _extra_bootloaders, _immutable, _polkit, persist, system
from .._errors import ConfirmGateError, PersistError, format_empty_edid_error
from .._naming import validate_connector
from ..persist._state import admin_cli, validate_delivery
from ._http import (
    DELIVERY,
    Reviews,
    _sanitize_public_text,
    body,
    confirmed,
    conflict,
    fields,
    flag,
    group_entries,
    hex_data,
    is_permission_error,
    is_pre_write_polkit_error,
    matches,
    privilege_or_polkit,
    use_polkit,
)
from ._trials import Trials


def _result(result: persist.InstallResult) -> dict[str, Any]:
    return {
        "success": result.success, "path": str(result.path), "paths": [str(p) for p in result.paths],
        "action": result.action, "rolled_back": result.rolled_back, "errors": result.errors,
        "trigger_fired": result.trigger_fired, "installation_id": result.installation_id,
        "activation": result.activation, "apply_verified": result.apply_verified,
        "backup_path": str(result.backup_path) if result.backup_path else None,
    }


def _installation_id(identifier: Any) -> str:
    if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
        raise ValueError("Expected a valid installation_id")
    return identifier


def _group_request(field: str, *extra: str) -> tuple[dict[str, Any], str | None]:
    data = body(field, optional=("dry_run", "confirm", "review_sha256", *extra))
    if flag(data, "dry_run"):
        if flag(data, "confirm") or "review_sha256" in data:
            raise ValueError("Check the group before submitting confirmation and its review hash")
        return data, None
    confirmed(data)
    supplied = data.get("review_sha256")
    if not isinstance(supplied, str) or not re.fullmatch("[0-9a-f]{64}", supplied):
        raise ValueError("Supply the review_sha256 from the group check")
    return data, supplied


def _removal_entries(rows: Any, *, minimum: int = 2) -> list[tuple[str, str]]:
    if not isinstance(rows, list) or not minimum <= len(rows) <= 16:
        raise ValueError(f"Choose {minimum} to 16 managed systemd installations")
    installations = []
    for row in rows:
        item = fields(row, ("connector", "installation_id"))
        validate_connector(item["connector"])
        installations.append((item["connector"], _installation_id(item["installation_id"])))
    if (len({connector for connector, _ in installations}) != len(rows)
            or len({identifier for _, identifier in installations}) != len(rows)):
        raise ValueError("Choose distinct connectors and installation IDs")
    return installations


def _change_installation(data: dict[str, Any], *, remove: bool) -> Response:
    connector, identifier = data["connector"], _installation_id(data["installation_id"])
    via_polkit = privilege_or_polkit("unpersist" if remove else "confirm")
    if via_polkit:
        op = "unpersist" if remove else "confirm"
        result = _polkit.invoke_persist_helper(
            op,
            {"connector": connector, "installation_id": identifier},
        )
        return jsonify(**result)
    current = persist.get_persistence_status(connector)
    method = current.get("installed_method")
    if identifier != current.get("installation_id") or method not in ("systemd", "udev", "firmware"):
        conflict("installation_changed", "This installation changed or is missing. Refresh its status.")
    if remove:
        removers: dict[str, Callable[..., bool]] = {
            "systemd": persist.remove_systemd_override,
            "udev": persist.remove_udev_override,
            "firmware": persist.remove_firmware_edid,
        }
        changed = removers[method](connector, confirm=True, expected_installation_id=identifier)
    else:
        if not current.get("pending_confirmation"):
            conflict("installation_changed", "This installation is not awaiting confirmation.")
        check = persist.confirm_oneshot if method == "udev" and current.get("udev_oneshot") else persist.confirm_grace
        changed = check(connector, confirm=True, expected_installation_id=identifier)
    if not changed:
        conflict("installation_changed", "The installation was not changed. Refresh its status.")
    return jsonify(
        success=True, connector=connector, method=method, installation_id=identifier,
        action="removed" if remove else "confirmed",
    )


def _polkit_preflight_group(
    edits: list[system.DisplayEdit],
    previous_ids: dict[str, str],
    removals: list[tuple[str, str]],
    *,
    allow_experimental: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    preflight_payload: dict[str, Any] = {
        "edits": [
            {
                "connector": edit.connector,
                "original_hex": edit.original.hex() if edit.original is not None else "",
                "candidate_hex": edit.candidate.hex(),
            }
            for edit in edits
        ],
        "previous_ids": previous_ids,
        "removals": [[c, i] for c, i in removals],
    }
    if allow_experimental:
        preflight_payload["allow_experimental"] = True
    helper_data = _polkit.invoke_live_recovery_helper("preflight_group", preflight_payload)
    raw_plan = helper_data.get("plan_sha256")
    if not isinstance(raw_plan, str) or not re.fullmatch("[0-9a-f]{64}", raw_plan):
        raise _polkit.PolkitHelperError(
            "Polkit helper returned an invalid group preflight plan.",
            status_code=502,
            code="polkit_protocol_error",
        )
    raw_planned = helper_data.get("displays")
    if not isinstance(raw_planned, list):
        raw_planned = helper_data.get("planned")
    if isinstance(raw_planned, list):
        planned: list[dict[str, Any]] = raw_planned
    else:
        planned = [
            {
                "connector": edit.connector,
                "paths": [str(p) for p in persist.planned_paths(edit.connector, "systemd", grace=True)],
                **({"previous_installation_id": previous_ids[edit.connector]}
                   if edit.connector in previous_ids else {}),
            }
            for edit in edits
        ]
    return raw_plan, planned


def _polkit_preflight_removal(installations: list[tuple[str, str]]) -> str:
    removals = [
        {"connector": connector, "installation_id": installation_id}
        for connector, installation_id in installations
    ]
    helper_data = _polkit.invoke_preflight_removal_helper(removals)
    raw_plan = helper_data.get("plan_sha256") or helper_data.get("review_sha256")
    if not isinstance(raw_plan, str) or not re.fullmatch("[0-9a-f]{64}", raw_plan):
        raise _polkit.PolkitHelperError(
            "Polkit helper returned an invalid removal preflight plan.",
            status_code=502,
            code="polkit_protocol_error",
        )
    return raw_plan


def _summarize_install_errors(errors: Any) -> str:
    if isinstance(errors, (list, tuple)) and errors:
        parts = [str(item).splitlines()[0].strip() for item in errors[:3] if str(item).strip()]
        if parts:
            summary = "; ".join(parts)
            if len(summary) > 300:
                summary = summary[:297].rstrip() + "..."
            return f"Installation failed: {summary}"
    return "Installation failed. Check its status and recovery details."


def _empty_edid_message(connector: str) -> str:
    try:
        connected: bool | None = system.connector_connected(connector)
    except (OSError, ValueError):
        connected = None
    return format_empty_edid_error(connector, connected=connected)


def _check_permanent_safety_web(
    connector: str,
    original: bytes,
    candidate: bytes,
    *,
    allow_untested: bool,
    allow_single_display_unsupervised: bool,
) -> tuple[Response, int] | None:
    """Enforce permanent-persist safety and return GUI-friendly structured refusals."""
    try:
        persist.require_permanent_persist_safety(
            connector,
            original,
            candidate,
            allow_untested=allow_untested,
            allow_single_display_unsupervised=allow_single_display_unsupervised,
        )
    except ValueError as exc:
        text = str(exc)
        low = text.lower()
        if "without a confirmed live display trial" in low:
            return jsonify(
                error=(
                    f"This edit for {connector} has not passed a live display trial on this boot. "
                    'Choose "Apply on next boot and ask me to confirm (recommended)", '
                    "test it live with Test on display, "
                    "or check \"Install permanently without a live display test on this boot\" to proceed."
                ),
                code="untested_permanent_refused",
                status=400,
                success=False,
                request_id=getattr(g, "request_id", None),
            ), 400
        if "unsupervised" in low or "single" in low:
            return jsonify(
                error=(
                    f"Untested permanent installation on single display {connector} cannot be completed "
                    "from the web editor without an SSH or serial recovery session. Choose "
                    "\"Apply on next boot and ask me to confirm (recommended)\", test this edit live first, or connect "
                    "a second display or SSH session before installing permanently."
                ),
                code="single_display_unsupervised_refused",
                status=400,
                success=False,
                request_id=getattr(g, "request_id", None),
            ), 400
        raise
    return None


def _live_trial_verified(connector: str, original: bytes, candidate: bytes) -> bool | None:
    probe = getattr(persist, "has_live_trial_witness", None)
    if not callable(probe):
        return False
    try:
        return bool(probe(connector, original, candidate))
    except PermissionError:
        return None
    except (OSError, ValueError):
        return False


def _single_display_flag(connector: str) -> bool | None:
    probe = getattr(system, "is_single_active_display", None)
    if not callable(probe):
        return None
    try:
        return bool(probe(connector))
    except (OSError, ValueError):
        return None


def _serialize_reset_entry(entry: Any) -> dict[str, Any]:
    if isinstance(entry, dict):
        return dict(entry)
    return {
        "connector": entry.connector,
        "outcome": entry.outcome,
        "method": entry.method,
        "installation_id": entry.installation_id,
        "mode": entry.mode,
        "backups": list(entry.backups),
        "issue": (
            _sanitize_public_text(entry.issue, default="Operation failed. Check installation status.")
            if entry.issue
            else None
        ),
        "recovery_record": entry.recovery_record,
        "kernel_parameter": entry.kernel_parameter,
        "boot_targets": list(entry.boot_targets),
        "plan_sha256": entry.plan_sha256,
    }


def _serialize_reset_report(report: Any, *, dry_run: bool) -> dict[str, Any]:
    if isinstance(report, dict):
        out = dict(report)
        out.setdefault("dry_run", dry_run)
        if out.get("issue"):
            out["issue"] = _sanitize_public_text(
                str(out["issue"]), default="Reset check reported an error. Check installation status.",
            )
        raw_items = out.get("installations")
        if isinstance(raw_items, list):
            sanitized_items = []
            for item in raw_items:
                if isinstance(item, dict):
                    row = dict(item)
                    if row.get("issue"):
                        row["issue"] = _sanitize_public_text(
                            str(row["issue"]), default="Operation failed. Check installation status.",
                        )
                    sanitized_items.append(row)
                else:
                    sanitized_items.append(item)
            out["installations"] = sanitized_items
        return out
    entries = [_serialize_reset_entry(item) for item in report.installations]
    removed = sum(1 for item in entries if item.get("outcome") == "removed")
    return {
        "ok": bool(report.ok),
        "dry_run": dry_run,
        "review_sha256": report.review_sha256,
        "issue": (
            _sanitize_public_text(report.issue, default="Reset check reported an error. Check installation status.")
            if report.issue
            else None
        ),
        "installations": entries,
        "removed": removed,
    }


def _probe_persistence_status(
    connector: str,
    *,
    loaded_hex: str | None = None,
    host_environment: dict[str, Any] | None = None,
    secure_boot: dict[str, Any] | None = None,
    desktop_environment: str | None = None,
) -> dict[str, Any]:
    """Call get_persistence_status, passing cached probes when the callable accepts them."""
    fn = persist.get_persistence_status
    params: Mapping[str, inspect.Parameter]
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if loaded_hex is not None and ("loaded_hex" in params or accepts_var_kw):
        kwargs["loaded_hex"] = loaded_hex
    if "host_environment" in params or accepts_var_kw:
        kwargs["host_environment"] = (
            dict(host_environment) if isinstance(host_environment, dict) else host_environment
        )
    if "secure_boot" in params or accepts_var_kw:
        kwargs["secure_boot"] = dict(secure_boot) if isinstance(secure_boot, dict) else secure_boot
    if "desktop_environment" in params or accepts_var_kw:
        kwargs["desktop_environment"] = desktop_environment
    result = fn(connector, **kwargs)
    return {"connector": connector, **result} if isinstance(result, dict) and "connector" not in result else result


def register_persistence(app: Flask, reviews: Reviews, trials: Trials) -> None:
    @app.get("/api/installations")
    def api_installations() -> Response:
        try:
            return jsonify(connectors=persist.list_installations())
        except PermissionError:
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} persist-status"
            abort(
                403,
                "Cannot read installation records (read-only status checks do not prompt via Polkit). "
                f"Check access with sudo {admin_cli()} persist-status.",
            )
        except (OSError, PersistError) as exc:
            detail = _sanitize_public_text(
                str(exc),
                exc,
                default="Cannot verify all installation records.",
            )
            conflict("installation_changed", f"{detail} Check them with sudo {admin_cli()} persist-status.")

    @app.post("/api/installations/status")
    def api_installations_status() -> Response:
        data = body(optional=("connector", "loaded_hex")) if (request.content_length or request.get_data()) else {}
        raw_connector = data.get("connector")
        raw_loaded = data.get("loaded_hex")
        if raw_loaded is not None and raw_connector is None:
            raise ValueError("Supply a connector when passing loaded_hex.")
        connector: str | None = None
        if raw_connector is not None:
            if not isinstance(raw_connector, str):
                raise ValueError("Expected a valid connector name.")
            validate_connector(raw_connector)
            connector = raw_connector
        loaded_hex: str | None = hex_data(data, "loaded_hex").hex() if raw_loaded is not None else None
        try:
            host_env: dict[str, Any] | None = _immutable.detect_host_environment().to_dict()
        except (OSError, ValueError):
            host_env = None
        try:
            secure_boot: dict[str, Any] | None = _extra_bootloaders.assess_uki_safety().to_dict()
        except (OSError, ValueError):
            secure_boot = None
        try:
            desktop_env: str | None = persist.detect_desktop_environment()
        except (OSError, ValueError):
            desktop_env = None
        list_error: str | None = None
        list_status = 0
        try:
            listed = list(persist.list_installations())
        except PermissionError:
            listed = []
            list_error = (
                "Cannot read installation records (read-only status checks do not prompt via Polkit). "
                f"Check access with sudo {admin_cli()} persist-status."
            )
            list_status = 403
        except (OSError, PersistError) as exc:
            listed = []
            list_error = _sanitize_public_text(str(exc), exc, default="Cannot verify all installation records.")
            list_status = 409
        targets = list(dict.fromkeys(([connector] if connector else []) + listed))
        statuses: dict[str, dict[str, Any]] = {}
        for name in targets:
            try:
                statuses[name] = _probe_persistence_status(
                    name,
                    loaded_hex=loaded_hex if name == connector else None,
                    host_environment=host_env,
                    secure_boot=secure_boot,
                    desktop_environment=desktop_env,
                )
            except (PermissionError, PersistError) as exc:
                statuses[name] = {
                    "connector": name,
                    "error": _sanitize_public_text(str(exc), exc, default="Cannot inspect installation status."),
                    "needs_sudo": is_permission_error(exc),
                }
            except (OSError, ValueError) as exc:
                statuses[name] = {
                    "connector": name,
                    "error": _sanitize_public_text(str(exc), exc, default="Cannot inspect installation status."),
                    "needs_sudo": False,
                }
        return jsonify(
            connectors=listed,
            statuses=statuses,
            host_environment=dict(host_env) if isinstance(host_env, dict) else host_env,
            secure_boot=dict(secure_boot) if isinstance(secure_boot, dict) else secure_boot,
            list_error=list_error,
            list_status=list_status,
        )

    @app.post("/api/installations/verify")
    def api_installations_verify() -> Response:
        if request.content_length or request.get_data():
            body()
        is_root = bool(hasattr(os, "geteuid") and os.geteuid() == 0)
        if not is_root and use_polkit():
            helper_data = _polkit.invoke_list_installations_helper()
            connectors = helper_data.get("connectors")
            if not isinstance(connectors, list):
                raise _polkit.PolkitHelperError(
                    "Polkit helper returned an invalid installation inventory.",
                    status_code=502,
                    code="polkit_protocol_error",
                )
            return jsonify(connectors=connectors)
        try:
            return jsonify(connectors=persist.list_installations())
        except PermissionError:
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} persist-status"
            abort(
                403,
                "Cannot read installation records (read-only status checks do not prompt via Polkit). "
                f"Check access with sudo {admin_cli()} persist-status.",
            )
        except (OSError, PersistError) as exc:
            detail = _sanitize_public_text(
                str(exc),
                exc,
                default="Cannot verify all installation records.",
            )
            conflict("installation_changed", f"{detail} Check them with sudo {admin_cli()} persist-status.")

    @app.post("/api/persist-status")
    def api_persist_status() -> Response:
        data = body("connector", optional=("loaded_hex", "elevate"))
        elevate = flag(data, "elevate")
        connector = data["connector"]
        validate_connector(connector)
        loaded = hex_data(data, "loaded_hex").hex() if "loaded_hex" in data else None
        if elevate and use_polkit():
            status_data = _polkit.invoke_persist_status_helper(connector, loaded_hex=loaded)
            return jsonify(**{**status_data, "connector": connector})
        try:
            status_data = persist.get_persistence_status(connector, loaded_hex=loaded)
        except (PermissionError, PersistError) as exc:
            if isinstance(exc, ConfirmGateError) or not is_permission_error(exc):
                raise
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} persist-status {connector}"
            if isinstance(exc, PermissionError):
                raise
            raise PermissionError(
                "Cannot inspect installation status (read-only status checks do not prompt via Polkit). "
                f"Run sudo {admin_cli()} persist-status {connector}."
            ) from exc
        return jsonify(**{**status_data, "connector": connector})

    @app.post("/api/persist")
    def api_persist() -> tuple[Response, int]:
        data = body(*DELIVERY, "connector", optional=(
            "dry_run", "method", "grace", "oneshot", "confirm", "previous_installation_id", "review_sha256",
            "allow_untested", "allow_single_display_unsupervised", "allow_experimental",
        ))
        dry = flag(data, "dry_run")
        allow_untested = flag(data, "allow_untested")
        allow_single = flag(data, "allow_single_display_unsupervised")
        allow_experimental = flag(data, "allow_experimental")
        explicit_mode = "grace" in data or "oneshot" in data
        grace, once = (flag(data, name) for name in ("grace", "oneshot"))
        if dry and flag(data, "confirm"):
            raise ValueError("Choose dry_run or confirmation, not both")
        if not dry:
            confirmed(data)
        supplied = data.get("review_sha256")
        if "review_sha256" in data and (
            dry or not isinstance(supplied, str) or not re.fullmatch("[0-9a-f]{64}", supplied)
        ):
            raise ValueError("Supply the review_sha256 from the installation preview only when confirming")
        # Even older callers that omit the field must never replace an unreviewed installation.
        expected = ""
        if "previous_installation_id" in data:
            prior = data["previous_installation_id"]
            if dry or (prior is not None and (not isinstance(prior, str) or not re.fullmatch("[0-9a-f]{32}", prior))):
                raise ValueError("Use the previous_installation_id from the installation check when confirming")
            expected = prior or ""
        connector, method = data["connector"], data.get("method", "auto")
        if method not in ("auto", "systemd", "udev", "firmware"):
            raise ValueError("method must be auto, systemd, udev or firmware")
        if once and (grace or method not in ("auto", "udev")):
            raise ValueError("One-shot requires udev and cannot be combined with grace")
        delivery = reviews.check(data, device=True)
        original, candidate = delivery.original, delivery.candidate
        via_polkit = False
        if not dry:
            via_polkit = privilege_or_polkit("persist")
        owner: str | None = None
        owner_deferred = False
        try:
            owner = (
                validate_delivery(connector, original, candidate, allow_experimental=True)
                if allow_experimental
                else validate_delivery(connector, original, candidate)
            )
        except (PermissionError, PersistError) as exc:
            if isinstance(exc, ConfirmGateError) or not is_permission_error(exc):
                raise
            if dry:
                if not use_polkit():
                    g.needs_sudo = True
                    g.sudo_command = f"sudo {admin_cli()} persist-status {connector}"
                    abort(
                        403,
                        "Cannot verify the installation or its backup (read-only checks do not prompt via Polkit). "
                        f"Check access with sudo {admin_cli()} persist-status {connector}.",
                    )
                owner_deferred = True
            elif via_polkit:
                owner_res = (
                    _polkit.invoke_validate_delivery_helper(
                        connector, original.hex(), candidate.hex(), allow_experimental=True,
                    )
                    if allow_experimental
                    else _polkit.invoke_validate_delivery_helper(connector, original.hex(), candidate.hex())
                )
                raw_owner = owner_res.get("replacement_id")
                if raw_owner is not None and not isinstance(raw_owner, str):
                    raise _polkit.PolkitHelperError(
                        "Polkit helper returned an invalid replacement installation ID.",
                        status_code=502,
                        code="polkit_protocol_error",
                    ) from exc
                owner = raw_owner
            else:
                raise
        if owner and not dry and expected != owner:
            conflict("installation_changed", "Review the active installation again before replacing it.")
        with trials.reserve(connector):
            try:
                current_edid = system.read_edid_from_drm(connector)
            except system._EmptyEdid as exc:
                raise ValueError(_empty_edid_message(connector)) from exc
            if current_edid != original:
                conflict("display_changed", "The display changed since preview. Read the connector again.")
            if via_polkit:
                reviews.check(data, device=True, consume=False)
                helper_payload: dict[str, Any] = {
                    "connector": connector,
                    "original_hex": original.hex(),
                    "candidate_hex": candidate.hex(),
                    "method": method,
                    "allow_untested": allow_untested,
                    "allow_single_display_unsupervised": allow_single,
                }
                if allow_experimental:
                    helper_payload["allow_experimental"] = True
                if explicit_mode:
                    helper_payload["grace"] = grace
                    helper_payload["oneshot"] = once
                if expected:
                    helper_payload["previous_installation_id"] = expected
                if supplied is not None:
                    helper_payload["review_sha256"] = supplied
                try:
                    persist_result = _polkit.invoke_persist_helper("persist", helper_payload)
                except BaseException as exc:
                    if not is_pre_write_polkit_error(exc):
                        with suppress(HTTPException):
                            reviews.check(data, device=True, consume=True)
                    raise
                with suppress(HTTPException):
                    reviews.check(data, device=True, consume=True)
                return jsonify(**persist_result), 200
            req_grace, req_once = grace, once
            if dry:
                def _invoke_preflight_persist() -> tuple[Response, int]:
                    preview_payload: dict[str, Any] = {
                        "connector": connector,
                        "original_hex": original.hex(),
                        "candidate_hex": candidate.hex(),
                        "method": method,
                        "explicit_mode": explicit_mode,
                        "grace": req_grace,
                        "oneshot": req_once,
                        "allow_untested": allow_untested,
                        "allow_single_display_unsupervised": allow_single,
                        "expected_owner": owner,
                    }
                    if allow_experimental:
                        preview_payload["allow_experimental"] = True
                    return jsonify(**_polkit.invoke_live_recovery_helper("preflight_persist", preview_payload)), 200

                if owner_deferred:
                    return _invoke_preflight_persist()
                try:
                    resolved, loader, image, recovery = persist.preflight_install(connector, method)
                    if not explicit_mode:
                        if resolved == "udev" and not persist._paths.uses_systemd_udev():
                            raise ValueError(
                                "Next-boot trial recovery requires systemd, which is not active on this host. "
                                "Choose an explicit one-shot udev trial (immediate, no countdown) or permanent "
                                "installation."
                            )
                        grace, once = True, False
                    if not grace and not once:
                        refusal = _check_permanent_safety_web(
                            connector,
                            original,
                            candidate,
                            allow_untested=allow_untested,
                            allow_single_display_unsupervised=allow_single,
                        )
                        if refusal is not None:
                            return refusal
                    try:
                        exp_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
                        previous = persist.preflight_candidate(
                            connector, candidate, resolved, grace=grace, oneshot=once, expected_original=original,
                            bootloader=loader, initramfs=image, **exp_kw,
                        )
                    except (PermissionError, PersistError) as exc:
                        if isinstance(exc, ConfirmGateError) or not is_permission_error(exc):
                            raise
                        if use_polkit():
                            return _invoke_preflight_persist()
                        g.needs_sudo = True
                        g.sudo_command = f"sudo {admin_cli()} persist {connector} <file> --dry-run"
                        abort(
                            403,
                            "Cannot verify the installation or its backup. "
                            f"Run the check as an administrator with sudo {admin_cli()} persist-status {connector}.",
                        )
                    if owner and previous != owner:
                        conflict("installation_changed", "The active installation changed. Read the connector again.")
                    plan = persist.installation_review(
                        connector, original, candidate, previous=previous, method=resolved, grace=grace, oneshot=once,
                        loader=loader, image=image, recovery=recovery,
                    )
                except (PermissionError, PersistError) as exc:
                    if isinstance(exc, ConfirmGateError) or not is_permission_error(exc):
                        raise
                    if not use_polkit():
                        g.needs_sudo = True
                        g.sudo_command = f"sudo {admin_cli()} persist-status {connector}"
                        raise PermissionError(
                            f"Cannot verify the installation. Run sudo {admin_cli()} persist-status {connector}."
                        ) from exc
                    return _invoke_preflight_persist()
                details: dict[str, Any] = {
                    "connector": connector, "dry_run": True, "method": resolved, "grace": grace, "oneshot": once,
                    "planned_paths": list(plan.paths), "recovery_entry": recovery,
                    "boot_targets": list(plan.boot_targets), "review_sha256": plan.sha256,
                    "live_trial_verified": _live_trial_verified(connector, original, candidate),
                    "single_display": _single_display_flag(connector),
                }
                return jsonify(**details, previous_installation_id=previous), 200
            resolved, loader, image, recovery = persist.preflight_install(connector, method)
            if not explicit_mode:
                if resolved == "udev" and not persist._paths.uses_systemd_udev():
                    raise ValueError(
                        "Next-boot trial recovery requires systemd, which is not active on this host. "
                        "Choose an explicit one-shot udev trial (immediate, no countdown) or permanent installation."
                    )
                grace, once = True, False
            if not grace and not once:
                refusal = _check_permanent_safety_web(
                    connector,
                    original,
                    candidate,
                    allow_untested=allow_untested,
                    allow_single_display_unsupervised=allow_single,
                )
                if refusal is not None:
                    return refusal
            previous = expected or None
            plan = persist.installation_review(
                connector, original, candidate, previous=previous, method=resolved, grace=grace, oneshot=once,
                loader=loader, image=image, recovery=recovery,
            )
            if supplied is not None and plan.sha256 != supplied:
                conflict(
                    "plan_changed",
                    "The installation plan changed. Check the current display and review the plan again.",
                )
            details = {
                "connector": connector, "dry_run": dry, "method": resolved, "grace": grace, "oneshot": once,
                "planned_paths": list(plan.paths), "recovery_entry": recovery, "boot_targets": list(plan.boot_targets),
                "review_sha256": plan.sha256,
            }
            # Consume under the connector reservation. The backend checks the
            # source again under its own process-wide installation lock.
            reviews.check(data, device=True, consume=True)
            exp_kw = {"allow_experimental": True} if allow_experimental else {}
            if resolved == "firmware":
                result = persist.install_firmware_edid(
                    connector, candidate, confirm=True, install_grace=grace, expected_original=original,
                    bootloader=loader, initramfs=image, expected_previous_installation_id=expected,
                    review_sha256=supplied, **exp_kw,
                )
            elif resolved == "systemd":
                result = persist.install_systemd_override(
                    connector, candidate, confirm=True, install_grace=grace, expected_original=original,
                    expected_previous_installation_id=expected, **exp_kw,
                )
            elif resolved == "udev":
                result = persist.install_udev_override(
                    connector, candidate, confirm=True, install_grace=grace, oneshot=once, expected_original=original,
                    expected_previous_installation_id=expected, **exp_kw,
                )
            else:
                raise ValueError("No supported installation method was found")
            details.update(_result(result), pending_confirmation=result.success and (once or grace))
            if not result.success:
                details.update(
                    code="install_failed",
                    request_id=g.request_id,
                    error=_summarize_install_errors(result.errors),
                )
                return jsonify(**details), 500
            return jsonify(**details), 200

    @app.post("/api/persist-group")
    def api_persist_group() -> Response:
        data, supplied = _group_request("displays", "previous_ids", "removals", "allow_experimental")
        dry = supplied is None
        allow_experimental = flag(data, "allow_experimental")
        removals = _removal_entries(data["removals"], minimum=1) if "removals" in data else []
        entries = group_entries(data["displays"], removal_count=len(removals))
        # Verify all signed reads and edits together. Group preflight checks each
        # candidate against its saved baseline, including limits hidden by an override.
        deliveries = reviews.check_many(entries)
        edits = [
            system.DisplayEdit(entry["connector"], delivery.original, delivery.candidate)
            for entry, delivery in zip(entries, deliveries, strict=True)
        ]
        previous = data.get("previous_ids", {})
        if not isinstance(previous, dict) or previous.keys() - {edit.connector for edit in edits}:
            raise ValueError("previous_ids must map selected connectors to installation IDs")
        previous_ids = {name: _installation_id(value) for name, value in previous.items()}
        if len(set(previous_ids.values())) != len(previous_ids):
            raise ValueError("Choose distinct prior installation IDs")
        connectors = [edit.connector for edit in edits] + [name for name, _ in removals]
        if len(set(connectors)) != len(connectors):
            raise ValueError("Choose distinct connectors for installation and removal")
        if set(previous_ids.values()).intersection(identifier for _, identifier in removals):
            raise ValueError("Each replacement and removal needs a distinct installation ID")
        via_polkit = False
        if not dry:
            via_polkit = privilege_or_polkit("persist")
            if removals:
                via_polkit = privilege_or_polkit("unpersist") or via_polkit
        options: dict[str, Any] = {"removals": removals} if removals else {}
        echo = {"removals": data["removals"]} if removals else {}
        with trials.reserve(connectors):
            for edit in edits:
                try:
                    current_edid = system.read_edid_from_drm(edit.connector)
                except system._EmptyEdid as exc:
                    raise ValueError(_empty_edid_message(edit.connector)) from exc
                if current_edid != edit.original:
                    conflict("display_changed", f"The display on {edit.connector} changed. Read it again.")
            polkit_planned: list[dict[str, Any]] | None = None
            if not dry and via_polkit:
                stored_plan = reviews.lookup_group_plan(supplied)
                if stored_plan is None or not matches(
                    supplied,
                    reviews.group_review(entries, stored_plan, removals=removals, record=False),
                ):
                    conflict("plan_changed", "The reviewed group changed. Check all displays again.")
                plan = stored_plan
            else:
                try:
                    group_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
                    plan = persist.preflight_group(edits, previous_ids=previous_ids, **group_kw, **options)
                except (PermissionError, PersistError) as exc:
                    if isinstance(exc, ConfirmGateError) or not is_permission_error(exc):
                        raise
                    if not use_polkit():
                        g.needs_sudo = True
                        g.sudo_command = f"sudo {admin_cli()} persist-status"
                        if isinstance(exc, PermissionError):
                            raise
                        raise PermissionError(
                            f"Cannot verify group installations. Run sudo {admin_cli()} persist-status."
                        ) from exc
                    plan, polkit_planned = (
                        _polkit_preflight_group(edits, previous_ids, removals, allow_experimental=True)
                        if allow_experimental
                        else _polkit_preflight_group(edits, previous_ids, removals)
                    )
            if dry:
                review = reviews.group_review(entries, plan, removals=removals)
                planned = polkit_planned if polkit_planned is not None else [
                    {
                        "connector": edit.connector,
                        "paths": [str(p) for p in persist.planned_paths(edit.connector, "systemd", grace=True)],
                        **({"previous_installation_id": previous_ids[edit.connector]}
                           if edit.connector in previous_ids else {}),
                    }
                    for edit in edits
                ]
                return jsonify(review_sha256=review, displays=planned, **echo)
            if not via_polkit:
                review = reviews.group_review(entries, plan, removals=removals, record=False)
                if not matches(supplied, review):
                    conflict("plan_changed", "The reviewed group changed. Check all displays again.")
            if via_polkit:
                reviews.check_many(entries, consume=False)
                group_payload: dict[str, Any] = {
                    "edits": [
                        {
                            "connector": edit.connector,
                            "original_hex": edit.original.hex() if edit.original is not None else "",
                            "candidate_hex": edit.candidate.hex(),
                        }
                        for edit in edits
                    ],
                    "review_sha256": plan,
                }
                if previous_ids:
                    group_payload["previous_ids"] = previous_ids
                if removals:
                    group_payload["removals"] = [
                        {"connector": name, "installation_id": ident} for name, ident in removals
                    ]
                if allow_experimental:
                    group_payload["allow_experimental"] = True
                try:
                    group_result = _polkit.invoke_persist_helper("persist_group", group_payload)
                except BaseException as exc:
                    if not is_pre_write_polkit_error(exc):
                        with suppress(HTTPException):
                            reviews.check_many(entries, consume=True)
                        reviews.consume_group_plan(supplied)
                    raise
                with suppress(HTTPException):
                    reviews.check_many(entries, consume=True)
                reviews.consume_group_plan(supplied)
                return jsonify(**group_result)
            reviews.check_many(entries, consume=True)
            reviews.consume_group_plan(supplied)
            group_kw = {"allow_experimental": True} if allow_experimental else {}
            results = persist.install_group(
                edits, previous_ids=previous_ids, review_sha256=plan, confirm=True, **group_kw, **options,
            )
            if len(results) != len(edits) or any(
                not item.success or not item.backup_path or not re.fullmatch("[0-9a-f]{32}", item.installation_id)
                for item in results
            ):
                raise PersistError("Cannot verify all installations. Check each connector's status.")
            return jsonify(displays=[
                {"connector": edit.connector, **_result(item)}
                for edit, item in zip(edits, results, strict=True)
            ], **echo)

    @app.post("/api/unpersist-group")
    def api_unpersist_group() -> Response:
        data, supplied = _group_request("installations")
        rows = data["installations"]
        installations = _removal_entries(rows)
        connectors = [name for name, _ in installations]
        via_polkit = False
        if supplied is not None:
            via_polkit = privilege_or_polkit("unpersist")
        with trials.reserve(connectors):
            try:
                plan = persist.preflight_removal(installations)
            except (PermissionError, PersistError) as exc:
                if isinstance(exc, ConfirmGateError) or not is_permission_error(exc):
                    raise
                if not use_polkit():
                    g.needs_sudo = True
                    g.sudo_command = f"sudo {admin_cli()} persist-status"
                    if isinstance(exc, PermissionError):
                        raise
                    raise PermissionError(
                        f"Cannot read installation records. Check access with sudo {admin_cli()} persist-status."
                    ) from exc
                if supplied is not None and via_polkit:
                    stored_removal_plan = reviews.lookup_removal_plan(supplied)
                    plan = (
                        stored_removal_plan
                        if stored_removal_plan is not None
                        else _polkit_preflight_removal(installations)
                    )
                else:
                    plan = _polkit_preflight_removal(installations)
            if supplied is None:
                review = reviews.removal_review(installations, plan, None)
                return jsonify(installations=rows, review_sha256=review)
            if via_polkit:
                reviews.removal_review(installations, plan, supplied, consume=False)
                removal_payload: dict[str, Any] = {
                    "installations": [
                        {"connector": name, "installation_id": ident} for name, ident in installations
                    ],
                    "review_sha256": plan,
                }
                try:
                    removal_result = _polkit.invoke_persist_helper("unpersist_group", removal_payload)
                except BaseException as exc:
                    if not is_pre_write_polkit_error(exc):
                        with suppress(HTTPException):
                            reviews.removal_review(installations, plan, supplied, consume=True)
                    raise
                with suppress(HTTPException):
                    reviews.removal_review(installations, plan, supplied, consume=True)
                return jsonify(**removal_result)
            reviews.removal_review(installations, plan, supplied)
            persist.remove_group(installations, confirm=True, review_sha256=plan)
            return jsonify(installations=rows, success=True)

    @app.post("/api/retry-service-reload")
    def retry_service_reload() -> Response:
        data = body("connector", "recovery_id", "confirm")
        confirmed(data)
        connector, identifier = data["connector"], data["recovery_id"]
        validate_connector(connector)
        if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{64}", identifier):
            raise ValueError("Use the service reload ID from persist-status")
        via_polkit = privilege_or_polkit("retry_service_reload")
        with trials.reserve(connector):
            if via_polkit:
                result = _polkit.invoke_persist_helper(
                    "retry_service_reload",
                    {"connector": connector, "recovery_id": identifier},
                )
                return jsonify(**result)
            persist.retry_service_reload(connector, expected_recovery_id=identifier, confirm=True)
        return jsonify(success=True, connector=connector, action="service_reloaded")

    @app.post("/api/confirm")
    @app.post("/api/unpersist")
    def change_installation() -> Response:
        data = body("connector", "installation_id", "confirm")
        confirmed(data)
        validate_connector(data["connector"])
        with trials.reserve(data["connector"]):
            return _change_installation(data, remove=request.path == "/api/unpersist")

    @app.post("/api/reset-all")
    def api_reset_all() -> tuple[Response, int]:
        data = body(optional=("dry_run", "confirm", "review_sha256"))
        dry = flag(data, "dry_run")
        if dry:
            if flag(data, "confirm") or "review_sha256" in data:
                raise ValueError("Preview all installations before confirming removal.")
            supplied: str | None = None
        else:
            confirmed(data)
            supplied = data.get("review_sha256")
            if not isinstance(supplied, str) or not re.fullmatch("[0-9a-f]{64}", supplied):
                raise ValueError("Supply the review digest from the reset preview.")

        cmd = f"sudo {admin_cli()} reset-all --dry-run"
        is_root = bool(hasattr(os, "geteuid") and os.geteuid() == 0)
        if not dry:
            if trials.has_active():
                conflict(
                    "operation_busy",
                    "A display trial or installation is still active. "
                    "Finish or cancel it before removing all saved installations.",
                )
            g.sudo_command = cmd
            via_polkit = privilege_or_polkit("reset_all")
            assert supplied is not None
            if via_polkit:
                helper_data = _polkit.invoke_reset_all_helper(supplied)
                return jsonify(**_serialize_reset_report(helper_data, dry_run=False)), 200
            report = persist.reset_all(confirm=True, review_sha256=supplied)
            return jsonify(**_serialize_reset_report(report, dry_run=False)), 200

        if not is_root and use_polkit():
            helper_data = _polkit.invoke_preflight_reset_all_helper()
            return jsonify(**_serialize_reset_report(helper_data, dry_run=True)), 200
        if not is_root:
            g.needs_sudo = True
            g.sudo_command = cmd
            raise PermissionError(
                f"Administrator access is required to preview all saved installations. Run {cmd}."
            )
        try:
            report = persist.preflight_reset_all()
        except PermissionError:
            g.needs_sudo = True
            g.sudo_command = cmd
            raise
        return jsonify(**_serialize_reset_report(report, dry_run=True)), 200
