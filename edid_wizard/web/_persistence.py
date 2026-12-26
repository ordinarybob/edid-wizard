"""HTTP adapter for persistent installations and their recorded owners."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from flask import Flask, Response, abort, g, jsonify, request

from .. import persist, system
from .._errors import PersistError
from .._naming import validate_connector
from ..persist._state import validate_delivery
from ._http import DELIVERY, Reviews, body, confirmed, fields, flag, group_entries, hex_data, matches, privilege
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
    privilege("unpersist" if remove else "confirm")
    current = persist.get_persistence_status(connector)
    method = current.get("installed_method")
    if identifier != current.get("installation_id") or method not in ("systemd", "udev", "firmware"):
        abort(409, "This installation changed or is missing. Refresh its status.")
    if remove:
        removers: dict[str, Callable[..., bool]] = {
            "systemd": persist.remove_systemd_override,
            "udev": persist.remove_udev_override,
            "firmware": persist.remove_firmware_edid,
        }
        changed = removers[method](connector, confirm=True, expected_installation_id=identifier)
    else:
        if not current.get("pending_confirmation"):
            abort(409, "This installation is not awaiting confirmation.")
        check = persist.confirm_oneshot if method == "udev" and current.get("udev_oneshot") else persist.confirm_grace
        changed = check(connector, confirm=True, expected_installation_id=identifier)
    if not changed:
        abort(409, "The installation was not changed. Refresh its status.")
    return jsonify(
        success=True, connector=connector, method=method, installation_id=identifier,
        action="removed" if remove else "confirmed",
    )


def register_persistence(app: Flask, reviews: Reviews, trials: Trials) -> None:
    @app.get("/api/installations")
    def api_installations() -> Response:
        try:
            return jsonify(connectors=persist.list_installations())
        except PermissionError:
            abort(403, "Cannot read installation records. Check access with edid-wizard persist-status.")
        except (OSError, PersistError):
            abort(409, "Cannot verify all installation records. Check them with edid-wizard persist-status.")

    @app.route("/api/persist-status", methods=["GET", "POST"])
    def api_persist_status() -> Response:
        if request.method == "POST":
            data = body("connector", optional=("loaded_hex",))
        else:
            if len(request.args.getlist("connector")) != 1:
                raise ValueError("Expected exactly one connector")
            data = fields(request.args.to_dict(), ("connector",))
        connector = data["connector"]
        validate_connector(connector)
        loaded = hex_data(data, "loaded_hex").hex() if "loaded_hex" in data else None
        return jsonify(connector=connector, **persist.get_persistence_status(connector, loaded_hex=loaded))

    @app.post("/api/persist")
    def api_persist() -> tuple[Response, int]:
        data = body(*DELIVERY, "connector", optional=(
            "dry_run", "method", "grace", "oneshot", "confirm", "previous_installation_id", "review_sha256",
            "allow_untested", "allow_single_display_unsupervised",
        ))
        dry = flag(data, "dry_run")
        allow_untested = flag(data, "allow_untested")
        allow_single = flag(data, "allow_single_display_unsupervised")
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
        owner = validate_delivery(connector, original, candidate)
        if owner and not dry and expected != owner:
            abort(409, "Review the active installation again before replacing it.")
        if not dry:
            privilege("persist")
        with trials.reserve(connector):
            if system.read_edid_from_drm(connector) != original:
                abort(409, "The display changed since preview. Read the connector again.")
            resolved, loader, image, recovery = persist.preflight_install(connector, method)
            if not explicit_mode:
                if resolved == "udev" and not persist._paths.uses_systemd_udev():
                    once, grace = True, False
                else:
                    grace, once = True, False
            if not grace and not once:
                persist.require_permanent_persist_safety(
                    connector,
                    original,
                    candidate,
                    allow_untested=allow_untested,
                    allow_single_display_unsupervised=allow_single,
                )
            if dry:
                try:
                    previous = persist.preflight_candidate(
                        connector, candidate, resolved, grace=grace, oneshot=once, expected_original=original,
                        bootloader=loader, initramfs=image,
                    )
                    if owner and previous != owner:
                        abort(409, "The active installation changed. Read the connector again.")
                except PermissionError:
                    abort(403, "Cannot verify the installation or its backup. Run the check as an administrator.")
            else:
                previous = expected or None
            plan = persist.installation_review(
                connector, original, candidate, previous=previous, method=resolved, grace=grace, oneshot=once,
                loader=loader, image=image, recovery=recovery,
            )
            if supplied is not None and plan.sha256 != supplied:
                abort(409, "The installation plan changed. Check the current display and review the plan again.")
            details: dict[str, Any] = {
                "connector": connector, "dry_run": dry, "method": resolved, "grace": grace, "oneshot": once,
                "planned_paths": list(plan.paths), "recovery_entry": recovery, "boot_targets": list(plan.boot_targets),
                "review_sha256": plan.sha256,
            }
            if dry:
                return jsonify(**details, previous_installation_id=previous), 200
            # Consume under the connector reservation. The backend checks the
            # source again under its own process-wide installation lock.
            reviews.check(data, device=True, consume=True)
            if resolved == "firmware":
                result = persist.install_firmware_edid(
                    connector, candidate, confirm=True, install_grace=grace, expected_original=original,
                    bootloader=loader, initramfs=image, expected_previous_installation_id=expected,
                    review_sha256=supplied,
                )
            elif resolved == "systemd":
                result = persist.install_systemd_override(
                    connector, candidate, confirm=True, install_grace=grace, expected_original=original,
                    expected_previous_installation_id=expected,
                )
            elif resolved == "udev":
                result = persist.install_udev_override(
                    connector, candidate, confirm=True, install_grace=grace, oneshot=once, expected_original=original,
                    expected_previous_installation_id=expected,
                )
            else:
                raise ValueError("No supported installation method was found")
            details.update(_result(result), pending_confirmation=result.success and (once or grace))
            if not result.success:
                details.update(code="install_failed", request_id=g.request_id,
                               error="Installation failed. Check its status and recovery details.")
                return jsonify(**details), 500
            return jsonify(**details), 200

    @app.post("/api/persist-group")
    def api_persist_group() -> Response:
        data, supplied = _group_request("displays", "previous_ids", "removals")
        dry = supplied is None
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
        if not dry:
            privilege("persist")
            if removals:
                privilege("unpersist")
        options: dict[str, Any] = {"removals": removals} if removals else {}
        echo = {"removals": data["removals"]} if removals else {}
        with trials.reserve(connectors):
            for edit in edits:
                if system.read_edid_from_drm(edit.connector) != edit.original:
                    abort(409, f"The display on {edit.connector} changed. Read it again.")
            plan = persist.preflight_group(edits, previous_ids=previous_ids, **options)
            review = reviews.group_review(entries, plan, removals=removals)
            if dry:
                planned = [
                    {
                        "connector": edit.connector,
                        "paths": [str(p) for p in persist.planned_paths(edit.connector, "systemd", grace=True)],
                        **({"previous_installation_id": previous_ids[edit.connector]}
                           if edit.connector in previous_ids else {}),
                    }
                    for edit in edits
                ]
                return jsonify(review_sha256=review, displays=planned, **echo)
            if not matches(supplied, review):
                abort(409, "The reviewed group changed. Check all displays again.")
            reviews.check_many(entries, consume=True)
            results = persist.install_group(
                edits, previous_ids=previous_ids, review_sha256=plan, confirm=True, **options,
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
        if supplied is not None:
            privilege("unpersist")
        with trials.reserve(connectors):
            plan = persist.preflight_removal(installations)
            review = reviews.removal_review(installations, plan, supplied)
            if supplied is None:
                return jsonify(installations=rows, review_sha256=review)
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
        privilege("retry_service_reload")
        with trials.reserve(connector):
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
