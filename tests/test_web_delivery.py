"""Observe the actual HTTP review, authorization, timeout and recovery paths.

All connector I/O is replaced by in-memory test doubles. The Flask session,
JSON parser, document editor, comparison, validation and trial worker are real.
"""

from __future__ import annotations

import io
import json
import threading
from contextlib import contextmanager
from pathlib import PurePosixPath

import pytest

pytest.importorskip("flask")

from edid_wizard import modifier, system  # noqa: E402
from edid_wizard.interchange import EXPORT_FORMATS, export_edid, import_edid  # noqa: E402
from edid_wizard.web.app import create_app  # noqa: E402
from tests.test_cru_interchange_parity import _cta, _dat, _edid, _reg  # noqa: E402
from tests.web_helpers import CONNECTOR, authenticated_client, delivery, device_delivery, local_client  # noqa: E402


@pytest.fixture
def app():
    return create_app()


@pytest.fixture
def client(app):
    return authenticated_client(app)


@pytest.fixture
def payload(client, monkeypatch, lg_g4_raw):
    return device_delivery(client, monkeypatch, lg_g4_raw)


@pytest.fixture
def effects(monkeypatch):
    calls = []
    closed = threading.Event()

    @contextmanager
    def simulate(connector, raw, *, confirm, activate, expected_original):
        assert confirm is True and activate is True and connector == CONNECTOR
        calls.append(("apply", raw, expected_original))
        try:
            snapshot = system.OverrideSnapshot(
                connector, expected_original, None, PurePosixPath("/mock/backup copy.bin"), raw, activate=True,
            )
            yield snapshot, lambda: calls.append("keep")
        finally:
            if calls[-1] != "keep":
                calls.append("undo")
            closed.set()

    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "write_trial", simulate)
    return calls, closed


def test_catalog_and_review_contract(client, payload):
    catalog = client.get("/api/catalog").json
    assert tuple(catalog["export_formats"]) == EXPORT_FORMATS
    assert "exe" in catalog["import_formats"] and "set_standard_timings" in catalog["operations"]
    source = client.post("/api/read/" + CONNECTOR, json={}).json
    assert source["origin"]["connector"] == CONNECTOR
    assert source["origin"]["original_sha256"] == source["review"]["sha256"] == source["document"]["sha256"]
    assert source["warnings"] == source["document"]["warnings"]
    assert source["edid_hex"] == payload["original_hex"] == source["parsed"]["raw"]
    assert source["review"]["can_activate"] is True


@pytest.mark.parametrize("fmt", EXPORT_FORMATS)
def test_file_delivery_roundtrip(client, lg_g4_raw, fmt):
    file = io.BytesIO(export_edid(lg_g4_raw, fmt))
    loaded = client.post("/api/import", data={"file": (file, "sample." + fmt), "format": fmt})
    assert loaded.status_code == 200
    assert loaded.json["origin"]["connector"] is None
    assert loaded.json["edid_hex"] == lg_g4_raw.hex()
    download = client.post("/api/export", json={**delivery(loaded.json), "format": fmt})
    assert download.status_code == 200 and import_edid(download.data) == lg_g4_raw
    assert download.headers["Content-Disposition"] == f"attachment; filename=edid-modified.{fmt}"
    assert client.post("/api/write", json={
        **delivery(loaded.json), "connector": CONNECTOR, "confirm": True,
    }).status_code == 409


def _default_export_bytes(raw, fmt):
    if fmt == "dat":
        return _dat(raw)
    width, separator = {"txt": (16, " "), "csv": (128, ",")}[fmt]
    return "".join(
        raw[i:i + width].hex(separator).upper() + "\r\n" for i in range(0, len(raw), width)
    ).encode("ascii")


def test_default_dat_export_uses_only_unchanged_reviewed_positions(client):
    _check_default_export(client, "dat")


@pytest.mark.parametrize("fmt", ["txt", "csv"])
def test_default_text_export_uses_only_unchanged_reviewed_positions(client, fmt):
    _check_default_export(client, fmt)


def _check_default_export(client, fmt):
    original = _edid(_cta("41 10"), _cta("41 04"), _cta("41 01"))
    candidate = _edid(_cta("41 10"), _cta("41 13"), _cta("41 01"))
    response = client.post("/api/modify", json={
        "edid_hex": original.hex(),
        "modifications": [{"type": "set_video_mode", "extension": 2, "params": {"index": 0, "vic": 19}}],
    })
    assert response.status_code == 200 and response.json["edid_hex"] == candidate.hex()
    assert response.json["review"]["default_extension_indices"] == [1, 3]
    ticket = {**delivery(response.json, original.hex()), "format": fmt}
    assert client.post("/api/export", json={**ticket, "default_extensions": [2]}).status_code == 400
    result = client.post("/api/export", json={**ticket, "default_extensions": [3, 1]})
    assert result.status_code == 200
    assert result.headers["Content-Disposition"] == f"attachment; filename=edid-cru-defaults.{fmt}"
    assert result.data == _default_export_bytes(candidate[:128] + bytes(128) + candidate[256:384], fmt)
    context = {"original_hex": original.hex(), "origin": ticket["origin"]}
    restored = client.post("/api/import", data={
        "file": (io.BytesIO(result.data), f"partial.{fmt}"),
        "defaults": (io.BytesIO(json.dumps(context).encode()), "original.json"),
    })
    assert restored.status_code == 200 and restored.json["restored_blocks"] == [1, 3]
    assert restored.json["edid_hex"] == candidate.hex() and restored.json["origin"] == ticket["origin"]
    assert client.post("/api/export", json=ticket).data == _default_export_bytes(candidate, fmt)


def test_default_dat_export_requires_exact_review_and_explicit_non_draft_dat(client):
    original = _edid(_cta("41 10"))
    source = client.post("/api/parse", json={"edid_hex": original.hex()}).json
    ticket = {**delivery(source), "default_extensions": [1]}
    assert client.post("/api/export", json=ticket).status_code == 400
    for fmt in ("bin", "inf", "hex"):
        assert client.post("/api/export", json={**ticket, "format": fmt}).status_code == 400
    for fmt in ("dat", "txt", "csv"):
        assert client.post("/api/export", json={**ticket, "format": fmt, "draft": True}).status_code == 400
        result = client.post("/api/export", json={**ticket, "format": fmt})
        assert result.data == _default_export_bytes(original[:128], fmt)
    ticket["format"] = "dat"
    for indices in (None, 1, "1", [], [True], [0], [1, 1], [2]):
        result = client.post("/api/export", json={**ticket, "default_extensions": indices})
        assert result.status_code == 400 and "Content-Disposition" not in result.headers
    other = _edid(_cta("41 04"))
    for key in ("original_hex", "edid_hex"):
        assert client.post("/api/export", json={**ticket, key: other.hex()}).status_code == 409
    assert client.post("/api/export", json=ticket).data == _dat(original[:128])


@pytest.mark.parametrize(("raw", "eligible", "valid"), [
    (_edid(_cta("e2 78 02"), _cta("41 04"), count=1), [2], True),
    (_edid(*([_cta("")] * 8)), [], True),
    (_edid(_cta("41 ff"), _cta("41 10")), [], False),
])
def test_default_dat_export_excludes_count_carrier_oversize_and_invalid_files(client, raw, eligible, valid):
    source = client.post("/api/parse", json={"edid_hex": raw.hex()}).json
    assert source["review"]["valid_export"] is valid
    assert source["review"]["default_extension_indices"] == eligible
    ticket = {**delivery(source), "format": "dat"}
    assert client.post("/api/export", json={**ticket, "default_extensions": [1]}).status_code == 400
    if eligible:
        assert client.post("/api/export", json={**ticket, "default_extensions": eligible}).data == _dat(raw[:256])


def test_duplicate_upload_inputs_refused(client, lg_g4_raw):
    repeated = [(io.BytesIO(lg_g4_raw), "same.bin"), (io.BytesIO(lg_g4_raw), "second.bin")]
    assert client.post("/api/import", data={"file": repeated}).status_code == 400
    assert client.post("/api/import", data={
        "file": (io.BytesIO(lg_g4_raw), "sample.bin"), "format": ["auto", "bin"],
    }).status_code == 400
    assert client.post("/api/parse", json={"edid_hex": lg_g4_raw.hex(), "connector": CONNECTOR}).status_code == 400


def test_damaged_extension_only_for_passive_inspection(client, lg_g4_raw):
    raw = lg_g4_raw[:-1] + bytes([lg_g4_raw[-1] ^ 1])
    viewed = client.post("/api/parse", data={"file": (io.BytesIO(raw), "file.bin")})
    assert viewed.status_code == 200 and viewed.json["edid_hex"] == raw.hex()
    assert viewed.json["warnings"] and not viewed.json["review"]["valid_export"]
    assert client.post("/api/import", data={"file": (io.BytesIO(raw), "file.bin")}).status_code == 400
    assert client.post("/api/export", json=delivery(viewed.json)).status_code == 400
    assert client.post("/api/export", json={**delivery(viewed.json), "draft": True}).status_code == 400


def _extension_upload(raw, block, *, context=None):
    row = f'HKR,EDID_OVERRIDE,"1",0x01,{block.hex(",")}\r\n'.encode("ascii")
    if context is None:
        context = json.dumps({"edid_hex": raw.hex(), "index": 1}).encode()
    return {
        "file": (io.BytesIO(row), "extension.inf"),
        "inf_extension": (io.BytesIO(context), "target.json"),
    }


def test_extension_inf_is_a_donor_only(app, client, monkeypatch):
    raw = _edid(_cta("42 04 10 65 03 0c 00 10 00"))
    block = _cta("41 10 65 03 0c 00 30 00")
    source = device_delivery(client, monkeypatch, raw)
    assert local_client(app).post("/api/import", data=_extension_upload(raw, block)).status_code == 401
    missing_csrf = authenticated_client(app, csrf=False)
    assert missing_csrf.post("/api/import", data=_extension_upload(raw, block)).status_code == 403
    donor = client.post("/api/import", data=_extension_upload(raw, block))
    assert donor.status_code == 200 and donor.json == {"source": _edid(block).hex()}

    step = {"type": "copy_extension", "params": {**donor.json, "source_index": 1, "index": 1}}
    result = client.post("/api/modify", json={
        **{key: source[key] for key in ("edid_hex", "original_hex", "origin")}, "modifications": [step],
    })
    assert result.status_code == 200 and result.json["origin"] == source["origin"]
    assert result.json["edid_hex"] == _edid(_cta("41 10 65 03 0c 00 10 00")).hex()
    assert result.json["review"]["changed"] and result.json["block_origins"] == [1]


def test_extension_inf_requires_one_exact_target_and_one_indexed_row(client):
    raw, block = _edid(_cta("42 04 10")), _cta("41 10")

    def upload():
        return _extension_upload(raw, block)

    assert client.post("/api/parse", data=upload()).status_code == 400
    assert client.post("/api/import", data={"file": upload()["file"]}).status_code == 400
    for key in ("file", "inf_extension"):
        assert client.post("/api/import", data={**upload(), key: [upload()[key], upload()[key]]}).status_code == 400
    row = upload()["file"][0].getvalue()
    for extra in ({"defaults": upload()["inf_extension"]}, {"format": "bin"}, {"index": "1"},
                  {"file": (io.BytesIO(row + row.replace(b'"1"', b'"2"')), "multiple.inf")}):
        assert client.post("/api/import", data={**upload(), **extra}).status_code == 400
    damaged = raw[:-1] + bytes([raw[-1] ^ 1])
    prefix = b'{"edid_hex":"' + raw.hex().encode() + b'",'
    for bad in (b"\xff", prefix + b'"index":true}', prefix + b'"index":1,"index":1}',
                prefix + b'"index":1,"origin":{}}', prefix + b'"index":2}',
                json.dumps({"index": 1, "edid_hex": damaged.hex()}).encode()):
        result = client.post("/api/import", data=_extension_upload(raw, block, context=bad))
        assert result.status_code == 400 and "source" not in result.json and "review_token" not in result.json


def _copy_upload(source, rows, fmt="inf", **packet):
    original = {"original_hex": source["edid_hex"], "origin": source["origin"], **packet}
    return {
        "file": (io.BytesIO(rows), "extensions." + fmt),
        "copy_extensions": (io.BytesIO(json.dumps(original).encode()), "original.json"),
    }


@pytest.mark.parametrize("fmt", ["inf", "dat"])
@pytest.mark.parametrize("live", [False, True])
def test_copy_extensions_reviews_only_the_localized_candidate(client, monkeypatch, fmt, live):
    raw = _edid(_cta("42 04 10 65 03 0c 00 10 00"), _cta("42 01 13"))
    first, second = _cta("41 10 65 03 0c 00 30 00"), _cta("41 13")
    expected = _edid(_cta("41 10 65 03 0c 00 10 00"), second)
    if live:
        source = device_delivery(client, monkeypatch, raw)
    else:
        source = client.post("/api/parse", json={"edid_hex": raw.hex()}).json
    if fmt == "inf":
        rows = _reg(2, second) + b"\r\n" + _reg(1, first)
    else:
        table = _dat(_edid(first, second)).splitlines(keepends=True)
        rows = b"".join(table[:3] + table[11:])  # Header followed by extensions only.
    upload = _copy_upload(source, rows, fmt)
    result = client.post("/api/import", data={**upload, "format": fmt})
    assert result.status_code == 200
    reviewed = result.json
    assert reviewed["origin"] == source["origin"] and reviewed["edid_hex"] == expected.hex()
    assert reviewed["copied_blocks"] == [1, 2] and "restored_blocks" not in reviewed and "source" not in reviewed
    assert reviewed["diff"] == client.post("/api/diff", json={
        "original_hex": raw.hex(), "modified_hex": expected.hex(),
    }).json
    ticket = delivery(reviewed, raw.hex())
    assert client.post("/api/export", json=ticket).data == expected
    unlocalized = {**ticket, "edid_hex": _edid(first, second).hex()}
    assert client.post("/api/export", json=unlocalized).status_code == 409


def test_copy_extensions_requires_one_authenticated_original(app, client, monkeypatch):
    raw = _edid(_cta("42 04 10"))
    source = device_delivery(client, monkeypatch, raw)
    rows = _reg(1, _cta("41 10"))

    def upload(**packet):
        return _copy_upload(source, rows, **packet)

    assert local_client(app).post("/api/import", data=upload()).status_code == 401
    assert authenticated_client(app, csrf=False).post("/api/import", data=upload()).status_code == 403
    assert client.post("/api/parse", data=upload()).status_code == 400
    assert client.post("/api/import", data={"file": upload()["file"]}).status_code == 400
    for extra in ({"original_hex": _edid(_cta("41 10")).hex()}, {"origin": {**source["origin"], "connector": None}}):
        result = client.post("/api/import", data=upload(**extra))
        assert result.status_code == 409 and "review_token" not in result.json
    for key in ("file", "copy_extensions"):
        assert client.post("/api/import", data={**upload(), key: [upload()[key], upload()[key]]}).status_code == 400
    for invalid in (
        upload(edid_hex=raw.hex()), {**upload(), "defaults": upload()["copy_extensions"]},
        {**upload(), "inf_extension": upload()["copy_extensions"]}, {**upload(), "format": "dat"},
        _copy_upload(source, rows + b"\n" + _reg(2, _cta("41 01"))), _copy_upload(source, export_edid(raw, "inf")),
    ):
        result = client.post("/api/import", data=invalid)
        assert result.status_code == 400 and "review_token" not in result.json and "edid_hex" not in result.json


def test_copy_extensions_keeps_higher_frl_as_an_offline_draft(client, effects, monkeypatch):
    forum = "67 03 0c 00 10 00 00 44 67 d8 5d c4 01 78 80 "
    raw = _edid(_cta(forum + "50"))
    source = device_delivery(client, monkeypatch, raw)
    incoming = _cta(forum + "60")
    response = client.post("/api/import", data=_copy_upload(source, _reg(1, incoming)))
    assert response.status_code == 200
    result = response.json
    assert result["origin"] == source["origin"] and result["copied_blocks"] == [1]
    assert result["review"]["can_draft"] and not result["review"]["valid_export"]
    assert not result["review"]["can_activate"] and "FRL" in str(result["review"]["errors"])
    ticket = delivery(result, raw.hex())
    assert client.post("/api/export", json=ticket).status_code == 400
    assert client.post("/api/export", json={**ticket, "draft": True}).data == _edid(incoming)
    assert client.post("/api/write", json={**ticket, "connector": CONNECTOR, "confirm": True}).status_code == 400
    assert not effects[0]


def _sparse_upload(source, raw):
    lines = export_edid(raw, "inf").splitlines(keepends=True)
    sparse = b"".join(line for line in lines if not line.startswith(b'HKR,EDID_OVERRIDE,"1",'))
    original = {"original_hex": source["edid_hex"], "origin": source["origin"]}
    return {
        "file": (io.BytesIO(sparse), "partial.inf"),
        "defaults": (io.BytesIO(json.dumps(original).encode()), "defaults.json"),
    }


def test_resolved_file_review_preserves_original_and_restored_blocks(client, lg_g4):
    source = client.post("/api/parse", json={"edid_hex": lg_g4.raw.hex()}).json
    edited = modifier.set_vrr_range(lg_g4, 48, 120).raw
    assert edited[128:256] == lg_g4.raw[128:256]
    assert client.post("/api/import", data={"file": _sparse_upload(source, edited)["file"]}).status_code == 400
    upload = _sparse_upload(source, edited)
    response = client.post("/api/import", data={**upload, "format": "inf"})
    assert response.status_code == 200
    result = response.json
    assert result["origin"] == source["origin"] and result["origin"]["connector"] is None
    assert result["restored_blocks"] == [1] and result["edid_hex"] == edited.hex()
    assert result["review"]["changed"] and result["review"]["valid_export"]
    assert result["diff"] == client.post("/api/diff", json={
        "original_hex": source["edid_hex"], "modified_hex": edited.hex(),
    }).json
    ticket = delivery(result, source["edid_hex"])
    assert client.post("/api/export", json=ticket).data == edited
    assert client.post("/api/write", json={**ticket, "connector": CONNECTOR, "confirm": True}).status_code == 409


def test_resolving_override_rechecks_capabilities_against_verified_display(client, payload, effects, lg_g4):
    expanded = modifier.set_max_frl_rate(lg_g4, 6).raw
    result = client.post("/api/import", data=_sparse_upload(payload, expanded)).json
    assert result["origin"] == payload["origin"] and result["restored_blocks"] == [1]
    assert result["edid_hex"] == expanded.hex()
    assert result["review"]["can_draft"] and not result["review"]["valid_export"]
    assert not result["review"]["can_activate"] and "FRL" in str(result["review"]["errors"])
    ticket = delivery(result, payload["original_hex"])
    assert client.post("/api/export", json=ticket).status_code == 400
    assert client.post("/api/export", json={**ticket, "draft": True}).data == expanded
    assert client.post("/api/write", json={**ticket, "connector": CONNECTOR, "confirm": True}).status_code == 400
    assert not effects[0]


def test_defaults_require_one_explicit_verified_source(client, payload, lg_g4_raw):
    forged = {**payload, "origin": {**payload["origin"], "connector": None}}
    assert client.post("/api/import", data=_sparse_upload(forged, lg_g4_raw)).status_code == 409
    assert client.post("/api/parse", data=_sparse_upload(payload, lg_g4_raw)).status_code == 400
    upload = _sparse_upload(payload, lg_g4_raw)
    assert client.post("/api/import", data={
        **upload, "defaults": [upload["defaults"], _sparse_upload(payload, lg_g4_raw)["defaults"]],
    }).status_code == 400
    for bad in (b"\xff", b'{"path":"monitor.bin"}', b'{"original_hex":"00","original_hex":"00","origin":{}}'):
        response = client.post("/api/import", data={
            "file": _sparse_upload(payload, lg_g4_raw)["file"], "defaults": (io.BytesIO(bad), "defaults.json"),
        })
        assert response.status_code == 400 and "review_token" not in response.json


def test_modify_review_keeps_origin_and_exact_diff(client, payload):
    source = {k: payload[k] for k in ("origin", "edid_hex", "original_hex")}
    edit = {"type": "set_serial_number", "params": {"serial": 1234}}
    first = client.post("/api/modify", json={**source, "modifications": [edit]}).json
    assert first["origin"] == payload["origin"]
    assert first["review"]["changed"] and not first["review"]["can_activate"]
    comparison = client.post("/api/diff", json={
        "original_hex": source["edid_hex"], "modified_hex": first["edid_hex"],
    })
    assert first["diff"] == comparison.json and first["diff"]["total_byte_changes"] > 0
    second = client.post("/api/modify", json={
        **source, "edid_hex": first["edid_hex"], "modifications": [],
    }).json
    assert second["origin"] == first["origin"] and second["diff"]["total_byte_changes"] == 0
    assert second["review"]["changed"] and second["review_token"] != first["review_token"]
    changed = delivery(first, payload["original_hex"])
    assert client.post("/api/write", json={**changed, "connector": CONNECTOR, "confirm": True}).status_code == 400
    exported = client.post("/api/export", json={**changed, "draft": True})
    assert exported.status_code == 200 and exported.data.hex() == first["edid_hex"]
    assert exported.headers["Content-Disposition"].endswith("edid-draft.bin")


def test_invalid_batch_does_not_commit_partial_result(client, payload):
    first = {"type": "set_serial_number", "params": {"serial": 1234}}
    invalid = {"type": "set_serial_number", "params": {"serial": True}}
    response = client.post("/api/modify", json={
        "edid_hex": payload["edid_hex"], "modifications": [first, invalid],
    })
    assert response.status_code == 400 and not response.json["committed"]
    assert response.json["applied_before_error"] == ["set_serial_number"]
    assert "No changes were committed" in response.json["error"]
    assert "edid_hex" not in response.json and "review_token" not in response.json


def test_no_binding_forgery_or_cross_session_replay(app, client, payload, effects):
    read = payload["original_hex"]
    changed = read[:-2] + ("00" if read[-2:] != "00" else "01")
    for alteration in (
        {"edid_hex": changed}, {"original_hex": changed}, {"review_token": "another"},
        {"origin": {**payload["origin"], "connector": "card0-DP-1"}},
        {"origin": {**payload["origin"], "original_sha256": "x"}},
        {"origin": {**payload["origin"], "token": "x"}}, {"connector": "card0-DP-1"},
    ):
        response = client.post("/api/write", json={**payload, **alteration})
        assert response.status_code == 409
    other = authenticated_client(app)
    assert other.post("/api/write", json=payload).status_code == 409
    assert not effects[0]


@pytest.mark.parametrize(("decision", "expected"), [("keep", "kept"), ("undo", "reverted")])
def test_direct_trial_locked_until_exact_decision(app, client, payload, effects, decision, expected):
    calls, closed = effects
    result = client.post("/api/write", json=payload)
    assert result.status_code == 200 and result.json["state"] == "pending"
    assert result.json["apply_verified"] and result.json["pending_confirmation"]
    assert result.json["backup_path"] == "/mock/backup copy.bin"
    assert "'/mock/backup copy.bin'" in result.json["recovery_command"]
    trial_id = result.json["trial_id"]
    assert not closed.is_set()
    assert client.post("/api/write", json=payload).status_code == 409
    assert client.get("/api/trials").json["trials"][0]["trial_id"] == trial_id
    assert client.post("/api/trial", json={"trial_id": trial_id, "decision": "status"}).json["state"] == "pending"
    other = authenticated_client(app)
    assert not other.get("/api/trials").json["trials"]
    assert other.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"}).status_code == 404
    result = client.post("/api/trial", json={"trial_id": trial_id, "decision": decision})
    assert result.status_code == 200 and result.json["state"] == expected
    assert result.json["apply_verified"] == (decision == "keep")
    assert closed.is_set()
    assert calls == [("apply", bytes.fromhex(payload["edid_hex"]), bytes.fromhex(payload["original_hex"])), decision]
    assert client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"}).status_code == 409


def test_abandoned_trial_restores_without_poll_or_client(client, payload, effects):
    calls, closed = effects
    result = client.post("/api/write", json={**payload, "timeout_seconds": 1})
    assert result.status_code == 200
    assert closed.wait(timeout=4) and calls[-1] == "undo"
    trial_id = result.json["trial_id"]
    assert client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"}).status_code == 409
    assert client.get("/api/trials").json["trials"][0]["state"] == "reverted"


@pytest.mark.parametrize(("exception", "status", "state"), [
    (ValueError("display changed"), 400, "failed"),
    (PermissionError("permission denied"), 403, "failed"),
    (BlockingIOError("busy"), 409, "failed"),
    (OSError("readback unavailable"), 500, "failed"),
    (system.OverrideRollbackError("Recovery required"), 500, "rollback_failed"),
])
def test_worker_reports_outcome_without_recommending_retry(client, payload, monkeypatch, exception, status, state):
    def fail(*args, **kwargs):
        raise exception

    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "write_trial", fail)
    response = client.post("/api/write", json=payload)
    assert response.status_code == status and response.json["state"] == state
    assert not response.json["apply_verified"] and not response.json.get("needs_sudo")
    assert client.get("/api/trials").json["trials"][0]["state"] == state


def test_rollback_failure_after_decision_keeps_recovery_visible(client, payload, monkeypatch):
    @contextmanager
    def failed_rollback(connector, raw, **kwargs):
        yield system.OverrideSnapshot(connector, raw, None, PurePosixPath("/mock/restore.bin"), raw), lambda: None
        raise system.OverrideRollbackError("Restore unavailable")

    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "write_trial", failed_rollback)
    started = client.post("/api/write", json=payload)
    result = client.post("/api/trial", json={"trial_id": started.json["trial_id"], "decision": "undo"})
    assert result.status_code == 500 and result.json["rollback_failed"]
    assert result.json["backup_path"] == "/mock/restore.bin"
    assert not result.json["pending_confirmation"] and result.json["state"] == "rollback_failed"


def test_full_history_only_evicts_an_outcome_when_a_new_worker_starts(app, effects, lg_g4_raw):
    from unittest.mock import Mock, patch

    from werkzeug.exceptions import Conflict

    trials = app.extensions["edid_wizard_trials"]
    edits = [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw)]

    def finish():
        trial = trials.start("browser", edits, 30, authorize=lambda: None)
        trial.cancel_unconfirmed()
        assert trial.wait_finished() is None and trial.result()[0]["state"] == "reverted"
        return trial.trial_id

    previous = [finish() for _ in range(32)]
    before = trials.recent("browser")
    with pytest.raises(Conflict, match="stale review"):
        trials.start("browser", edits, 30, authorize=Mock(side_effect=Conflict("stale review")))
    assert trials.recent("browser") == before
    with (
        patch.object(threading.Thread, "start", side_effect=RuntimeError("worker unavailable")),
        pytest.raises(RuntimeError, match="worker unavailable"),
    ):
        trials.start("browser", edits, 30, authorize=lambda: None)
    assert trials.recent("browser") == before
    newest = finish()
    assert [row["trial_id"] for row in trials.recent("browser")] == [newest, *reversed(previous[1:])]
