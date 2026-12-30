"""Observe the actual HTTP review, authorization, timeout and recovery paths.

All connector I/O is replaced by in-memory test doubles. The Flask session,
JSON parser, document editor, comparison, validation and trial worker are real.
"""

from __future__ import annotations

import io
import json
import shlex
import threading
from contextlib import contextmanager
from pathlib import PurePosixPath

import pytest

pytest.importorskip("flask")

from edid_wizard import interchange, modifier, system  # noqa: E402
from edid_wizard.interchange import EXPORT_FORMATS, export_edid, import_edid  # noqa: E402
from edid_wizard.parser import parse_edid  # noqa: E402
from edid_wizard.web.app import create_app  # noqa: E402
from tests.test_cru_interchange_parity import _cta, _dat, _edid, _extension_table, _nested, _reg  # noqa: E402
from tests.test_video_references import _TYPE7  # noqa: E402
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
    def simulate(connector, raw, *, confirm, activate, expected_original, expected_override):
        assert expected_override == b""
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
    assert source["review"]["existing_warnings"] == source["warnings"]
    assert not source["review"]["new_warnings"]
    assert source["edid_hex"] == payload["original_hex"] == source["parsed"]["raw"]
    assert source["review"]["can_activate"] is True


def _complete_upload(source, data, fmt="bin"):
    packet = {"origin": source["origin"], "original_hex": source["original_hex"]}
    return {
        "complete": (io.BytesIO(json.dumps(packet).encode()), "complete.json"),
        "file": (io.BytesIO(data), "candidate." + fmt),
    }


@pytest.mark.parametrize("fmt", EXPORT_FORMATS)
def test_complete_file_review_binds_exact_bytes_to_a_fresh_read(client, payload, lg_g4, monkeypatch, fmt):
    candidate = modifier.set_base_features(lg_g4, gamma=2.3).raw
    reads = []

    def read(connector):
        reads.append(connector)
        return lg_g4.raw

    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read)
    upload = _complete_upload(payload, export_edid(candidate, fmt), fmt)
    result = client.post("/api/import", data=upload)
    assert result.status_code == 200 and reads == [CONNECTOR]
    data = result.json
    assert data["origin"] == payload["origin"] and data["edid_hex"] == candidate.hex()
    assert data["review"]["can_activate"] and data["review"]["changed"]
    assert data["diff"] == client.post("/api/diff", json={
        "original_hex": lg_g4.raw.hex(), "modified_hex": candidate.hex(),
    }).json
    reviewed = delivery(data, payload["original_hex"])
    assert client.post("/api/export", json=reviewed).data == candidate
    assert client.post("/api/export", json={**reviewed, "edid_hex": payload["edid_hex"]}).status_code == 409


def test_complete_file_requires_a_signed_live_origin_and_strict_input(app, client, payload, lg_g4_raw, monkeypatch):
    offline = delivery(client.post("/api/parse", json={"edid_hex": lg_g4_raw.hex()}).json)
    wrong = {**payload, "origin": {**payload["origin"], "connector": "card0-DP-1"}}
    damaged = lg_g4_raw[:-1] + bytes([lg_g4_raw[-1] ^ 1])
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda _: pytest.fail("Unexpected read"))

    def upload(source=payload, data=lg_g4_raw):
        return _complete_upload(source, data)

    assert authenticated_client(app).post("/api/import", data=upload()).status_code == 409
    assert client.post("/api/parse", data=upload()).status_code == 400
    for request, status in (
        (upload(offline), 400), (upload(wrong), 409), (upload({**payload, "original_hex": damaged.hex()}), 409),
        (upload(data=damaged), 400), (upload(data=lg_g4_raw[:128]), 400),
        ({**upload(), "defaults": upload()["complete"]}, 400),
        ({**upload(), "complete": [upload()["complete"], upload()["complete"]]}, 400),
    ):
        result = client.post("/api/import", data=request)
        assert result.status_code == status and "review_token" not in result.json


@pytest.mark.parametrize("limit", ["identity", "frl", "driver"])
def test_complete_file_obeys_delivery_limits(client, payload, effects, lg_g4, monkeypatch, limit):
    if limit == "identity":
        raw = modifier.set_serial_number(lg_g4, int.from_bytes(lg_g4.raw[12:16], "little") ^ 1).raw
    elif limit == "frl":
        raw = modifier.set_max_frl_rate(lg_g4, 6).raw
    else:
        raw = modifier.set_base_features(lg_g4, gamma=2.3).raw

        def refuse(connector, candidate, **kwargs):
            assert connector == CONNECTOR and candidate == raw
            raise ValueError("Driver capacity exceeded")

        monkeypatch.setattr(system, "validate_driver_capacity", refuse)
    result = client.post("/api/import", data=_complete_upload(payload, raw)).json
    review = result["review"]
    assert result["edid_hex"] == raw.hex() and review["can_draft"] and not review["can_activate"]
    assert review["valid_export"] == (limit != "frl")
    ticket = delivery(result, payload["original_hex"])
    assert client.post("/api/export", json=ticket).status_code == (400 if limit == "frl" else 200)
    assert client.post("/api/export", json={**ticket, "draft": True}).data == raw
    assert client.post("/api/write", json={**ticket, "connector": CONNECTOR, "confirm": True}).status_code == 400
    assert not effects[0]


def test_complete_file_trial_uses_the_read_for_backup_and_undo(client, payload, effects, lg_g4):
    candidate = modifier.set_base_features(lg_g4, gamma=2.3).raw
    result = client.post("/api/import", data=_complete_upload(payload, candidate)).json
    ticket = delivery(result, payload["original_hex"])
    calls, closed = effects
    assert not calls
    trial = client.post("/api/write", json={**ticket, "connector": CONNECTOR, "confirm": True}).json
    assert trial["backup_path"] == "/mock/backup copy.bin"
    undo = client.post("/api/trial", json={"trial_id": trial["trial_id"], "decision": "undo"})
    assert undo.json["state"] == "reverted" and closed.is_set()
    assert calls == [("apply", candidate, lg_g4.raw), "undo"]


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
    for fmt in ("bin", "hex"):
        assert client.post("/api/export", json={**ticket, "format": fmt}).status_code == 400
    assert client.post("/api/export", json={**ticket, "format": "inf", "draft": True}).status_code == 400
    partial = client.post("/api/export", json={**ticket, "format": "inf"})
    assert partial.status_code == 200 and interchange.resolve_defaults(original, partial.data) == (original, (1,))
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
    assert reviewed["relinked_blocks"] == []
    assert reviewed["diff"] == client.post("/api/diff", json={
        "original_hex": raw.hex(), "modified_hex": expected.hex(),
    }).json
    ticket = delivery(reviewed, raw.hex())
    assert client.post("/api/export", json=ticket).data == expected
    unlocalized = {**ticket, "edid_hex": _edid(first, second).hex()}
    assert client.post("/api/export", json=unlocalized).status_code == 409


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_indexed_review_separates_supplied_rows_from_relinked_timing_references(client, fmt):
    incoming = _cta(_TYPE7)
    before = _edid(_cta(""), _cta(_TYPE7 + " e2 0d 91"), _nested("e2 08 91"))
    expected = _edid(incoming, _cta(_TYPE7 + " e2 0d 92"), _nested("e2 08 92"))
    source = client.post("/api/parse", json={"edid_hex": before.hex()}).json
    rows = _reg(1, incoming) if fmt == "inf" else _extension_table(expected, 1)
    result = client.post("/api/import", data=_copy_upload(source, rows, fmt))
    assert result.status_code == 200
    review = result.json
    assert review["copied_blocks"] == [1] and review["relinked_blocks"] == [2, 3]
    assert review["origin"] == source["origin"] and review["edid_hex"] == expected.hex()
    ticket = delivery(review, before.hex())
    assert client.post("/api/export", json={**ticket, "draft": True}).data == expected


@pytest.mark.parametrize("single", [False, True], ids=["copy-extensions", "copy-from-inf"])
@pytest.mark.parametrize(("local", "incoming", "expected"), [
    ("41 04", "41 04 65 03 0c 00 20 00", None),
    ("41 04 65 03 0c 00 10 00", "41 04", None),
    ("41 10 65 03 0c 00 30 00", "41 04 65 03 0c 00 20 00", "41 04 65 03 0c 00 30 00"),
    ("41 10", "41 04", "41 04"),
], ids=["borrow-address", "drop-address", "keep-local-address", "no-address"])
def test_inf_copy_matches_hdmi_addresses_by_physical_slot(client, single, local, incoming, expected):
    sibling = _cta("65 03 0c 00 10 00")
    original = _edid(_cta(local), sibling)
    source = client.post("/api/parse", json={"edid_hex": original.hex()}).json
    block = _cta(incoming)
    upload = _extension_upload(original, block) if single else _copy_upload(source, _reg(1, block))
    result = client.post("/api/import", data=upload)
    if expected is None:
        assert result.status_code == 400 and "physical address" in result.json["error"]
        assert not {"review_token", "source", "edid_hex"}.intersection(result.json)
        return

    assert result.status_code == 200
    if single:
        assert result.json == {"source": _edid(block, sibling).hex()}
        step = {"type": "copy_extension", "params": {**result.json, "source_index": 1, "index": 1}}
        result = client.post("/api/modify", json={
            "edid_hex": original.hex(), "original_hex": original.hex(), "origin": source["origin"],
            "modifications": [step],
        })
        assert result.status_code == 200 and result.json["block_origins"] == [1, 2]
    else:
        assert result.json["copied_blocks"] == [1] and result.json["relinked_blocks"] == []
    assert result.json["edid_hex"] == _edid(_cta(expected), sibling).hex()
    assert result.json["origin"] == source["origin"]


@pytest.mark.parametrize("single", [False, True])
def test_indexed_import_rejects_an_unrelated_retained_change(client, monkeypatch, single):
    original = _edid(_cta("41 04"), _cta("41 10"))
    incoming = _cta("41 13")
    unexpected = parse_edid(_edid(incoming, _cta("41 1f")))
    if single:
        upload = _extension_upload(original, incoming)
        method = "copy_extension"
    else:
        source = client.post("/api/parse", json={"edid_hex": original.hex()}).json
        upload = _copy_upload(source, _reg(1, incoming))
        method = "copy_indexed_blocks"
    monkeypatch.setattr(interchange, method, lambda *args, **kwargs: unexpected)
    result = client.post("/api/import", data=upload)
    assert result.status_code == 400 and "unrelated data in extension 2" in result.json["error"]
    assert not {"review_token", "source", "edid_hex"}.intersection(result.json)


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


def test_trial_observation_requires_consistent_readbacks(app, client, payload, effects, monkeypatch):
    from unittest.mock import Mock

    candidate = bytes.fromhex(payload["edid_hex"])
    other = _edid(_cta("41 10"))
    samples = [
        (system.OverrideStatus(True, candidate, candidate), "active"),
        (system.OverrideStatus(True, other, candidate), "staged"),
        (system.OverrideStatus(True, candidate, other), "conflict"),
        (system.OverrideStatus(True, candidate, None), "conflict"),
        (system.OverrideStatus(True, candidate, candidate, "invalid override"), "unavailable"),
        (system.OverrideStatus(True, b"", candidate), "unavailable"),
        (system.OverrideStatus(False, b"", candidate), "disconnected"),
        (FileNotFoundError(), "unavailable"),
        (PermissionError(), "unavailable"),
        (ValueError("changed during read"), "unavailable"),
    ]
    read = Mock(side_effect=[sample for sample, _ in samples])
    monkeypatch.setattr(system, "override_status", read)
    trial = client.post("/api/write", json=payload).json
    request = {"trial_id": trial["trial_id"], "decision": "observe"}
    assert client.post("/api/trial", json=request).status_code == 409
    kept = client.post("/api/trial", json={**request, "decision": "keep"}).json
    assert kept["activation"] == "active" and kept["apply_verified"]
    assert shlex.split(kept["recovery_preview_command"])[-3:] == [
        "restore-override", "/mock/backup copy.bin", "--dry-run",
    ]
    assert authenticated_client(app).post("/api/trial", json=request).status_code == 404
    assert client.post("/api/trial", json={**request, "connector": CONNECTOR}).status_code == 400
    history = client.get("/api/trials").json["trials"][0]
    assert history == client.post("/api/trial", json={**request, "decision": "status"}).json
    assert history["state"] == "kept" and history["verified_at_keep"]
    assert history["activation"] == "not_checked" and not history["apply_verified"]
    read.assert_not_called()
    for _, expected in samples:
        result = client.post("/api/trial", json=request)
        assert result.status_code == 200 and result.json["trial_id"] == trial["trial_id"]
        row, = result.json["observations"]
        assert row["connector"] == CONNECTOR and row["sha256"] == kept["sha256"]
        assert row["activation"] == expected
        read.assert_called_with(CONNECTOR, allow_empty=True)
    assert client.get("/api/trials").json["trials"] == [history]
    assert read.call_count == len(samples) and len(effects[0]) == 2


def test_recovery_needs_a_fresh_review_when_the_original_edid_returns(client, payload, effects, lg_g4, monkeypatch):
    from unittest.mock import Mock

    candidate = modifier.set_base_features(lg_g4, gamma=2.3).raw
    imported = client.post("/api/import", data=_complete_upload(payload, candidate)).json
    ticket = delivery(imported, payload["original_hex"])
    trial = client.post("/api/write", json={**ticket, "connector": CONNECTOR, "confirm": True}).json
    trial_id = trial["trial_id"]
    assert client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"}).json["state"] == "kept"
    saved = system.OverrideSnapshot(
        CONNECTOR, lg_g4.raw, None, PurePosixPath(trial["backup_path"]), candidate, activate=True,
    )
    # An external reset cleared the slot before Linux refreshed the reported EDID.
    review = Mock(return_value=system.OverrideStatus(True, candidate, None))
    restore = Mock()
    monkeypatch.setattr(system, "load_override_snapshot", lambda path: saved)
    monkeypatch.setattr(system, "review_restore_override", review)
    monkeypatch.setattr(system, "restore_override", restore)
    route = "/api/trial/recovery"
    request = {"trial_id": trial_id, "connector": CONNECTOR, "action": "restore"}
    first = client.post(route, json={**request, "dry_run": True}).json
    assert first["verify_returned"] is False and first["override_sha256"] is None

    review.return_value = system.OverrideStatus(True, lg_g4.raw, None)
    stale = client.post(route, json={**request, "confirm": True, "review_sha256": first["review_sha256"]})
    assert stale.status_code == 409 and "recovery review changed" in stale.json["error"]
    assert stale.json["reason"] == "recovery_stale"
    assert "recovery" not in client.get("/api/trials").json["trials"][0]
    fresh = client.post(route, json={**request, "dry_run": True}).json
    assert fresh["verify_returned"] is True and fresh["edid_sha256"] == fresh["restore_edid_sha256"]
    approved = {**request, "confirm": True, "review_sha256": fresh["review_sha256"]}
    wrong = client.post(route, json={**approved, "connector": "card0-DP-9"})
    assert wrong.status_code == 404 and "No such connector in this trial" in wrong.json["error"]
    restore.assert_not_called()
    result = client.post(route, json=approved)
    assert result.status_code == 200 and result.json["recovery_verified"]
    restore.assert_called_once_with(saved, confirm=True, reviewed=review.return_value, verify_returned=True)
    assert effects[0] == [("apply", candidate, lg_g4.raw), "keep"]


def test_abandoned_trial_restores_without_poll_or_client(client, payload, effects):
    calls, closed = effects
    result = client.post("/api/write", json={**payload, "timeout_seconds": 1})
    assert result.status_code == 200
    assert closed.wait(timeout=4) and calls[-1] == "undo"
    trial_id = result.json["trial_id"]
    assert client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"}).status_code == 409
    reverted = client.get("/api/trials").json["trials"][0]
    assert reverted["state"] == "reverted"
    assert reverted["restored_edid_sha256"] == payload["origin"]["original_sha256"]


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
    edits = [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw, expected_override=b"")]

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


def test_installation_original_and_override_status_polkit_fallbacks(client, monkeypatch, lg_g4_raw):
    import os

    from edid_wizard import _polkit, persist
    from edid_wizard._polkit_contract import PolkitStatus
    from edid_wizard.persist._state import digest

    sha = digest(lg_g4_raw)
    ident = "ab" * 16
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: True)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: PolkitStatus(available=True, reason="ready"))
    monkeypatch.setattr(
        system, "override_status", lambda connector, **kw: (_ for _ in ()).throw(PermissionError("0700 debugfs")),
    )
    monkeypatch.setattr(
        _polkit,
        "invoke_override_status_helper",
        lambda connector, *, sha256=None: {
            "connector": connector, "connected": True, "active": True,
            "edid_sha256": sha, "override_sha256": sha, "override_hex": lg_g4_raw.hex(),
        },
        raising=False,
    )
    ov = client.post("/api/override-status", json={"connector": CONNECTOR, "sha256": sha})
    assert ov.status_code == 200 and ov.json["override_hex"] == lg_g4_raw.hex()

    monkeypatch.setattr(
        persist,
        "get_persistence_status",
        lambda connector, **kw: {"state_label": "access_limited", "pre_install_hex": None},
    )
    monkeypatch.setattr(
        _polkit,
        "invoke_installation_original_helper",
        lambda connector, installation_id, expected_sha: {
            "connector": connector, "installation_id": installation_id,
            "sha256": expected_sha, "edid_hex": lg_g4_raw.hex(),
        },
        raising=False,
    )
    orig = client.post(
        "/api/installation-original",
        json={"connector": CONNECTOR, "installation_id": ident, "sha256": sha},
    )
    assert orig.status_code == 200 and orig.json["edid_hex"] == lg_g4_raw.hex()


def test_document_marks_replacement_check_limited_on_permission_error(client, monkeypatch, lg_g4):
    from edid_wizard._errors import PersistError

    def wrapped_deny(*args):
        raise PersistError("locked") from PermissionError("denied")

    candidate = modifier.set_max_frl_rate(lg_g4, 6).raw
    source = device_delivery(client, monkeypatch, lg_g4.raw)
    monkeypatch.setattr("edid_wizard.web.app.validate_delivery", wrapped_deny)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda _: lg_g4.raw)
    imported = client.post("/api/import", data=_complete_upload(source, candidate))
    assert imported.status_code == 200
    assert imported.json["review"]["replacement_check_limited"] is True
    assert "Administrator" in imported.json["review"]["replacement_check_error"]


def test_polkit_trial_session_env_observe_recovery_and_unlaunched_no_burn(
    app, client, monkeypatch, lg_g4_raw, tmp_path,
):
    import os

    from edid_wizard import _polkit
    from edid_wizard._polkit_contract import PolkitHelperError, PolkitStatus
    from edid_wizard.persist._state import digest

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    monkeypatch.setenv("UNRELATED_SECRET", "do-not-forward")
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: True)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: PolkitStatus(available=True, reason="ready"))
    monkeypatch.setattr(system, "require_root", lambda action: (_ for _ in ()).throw(PermissionError("root needed")))
    monkeypatch.setattr(
        system, "override_status", lambda connector, **kw: (_ for _ in ()).throw(PermissionError("0700 debugfs")),
    )

    captured_kwargs: dict[str, object] = {}
    backup_path = str(tmp_path / "polkit-trial.bin")
    attempts = {"start": 0}

    class _Session:
        def start(self, edits, timeout_seconds, *, session_uid=None, session_env=None):
            attempts["start"] += 1
            captured_kwargs["session_uid"] = session_uid
            captured_kwargs["session_env"] = session_env
            if attempts["start"] == 1:
                raise PolkitHelperError("pkexec missing", status_code=503, code="polkit_not_launched")
            return {
                "snapshots": [{
                    "connector": CONNECTOR, "original_sha256": digest(lg_g4_raw),
                    "applied_sha256": digest(lg_g4_raw), "previous_sha256": None,
                    "backup_path": backup_path, "metadata_sha256": "c" * 64, "activate": True,
                }],
                "signals": {},
            }

        def decide(self, decision):
            return {"state": "kept" if decision == "keep" else "reverted"}

        def close(self):
            pass

    monkeypatch.setattr(_polkit, "PolkitLiveTrialSession", _Session)
    ticket = device_delivery(client, monkeypatch, lg_g4_raw)

    unlaunched = client.post("/api/write", json={**ticket, "timeout_seconds": 20})
    assert unlaunched.status_code == 503 and unlaunched.json["needs_sudo"] is True
    assert client.get("/api/trials").json["trials"] == []

    started = client.post("/api/write", json={**ticket, "timeout_seconds": 20})
    assert started.status_code == 200
    assert captured_kwargs["session_uid"] == 1000
    assert captured_kwargs["session_env"]["WAYLAND_DISPLAY"] == "wayland-1"
    assert "UNRELATED_SECRET" not in captured_kwargs["session_env"]
    trial_id = started.json["trial_id"]
    kept = client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"})
    assert kept.status_code == 200 and kept.json["state"] == "kept"

    monkeypatch.setattr(
        _polkit,
        "invoke_override_status_helper",
        lambda connector, *, sha256=None: {
            "connector": connector, "connected": True, "active": True,
            "edid_sha256": digest(lg_g4_raw), "override_sha256": digest(lg_g4_raw), "activation_issue": None,
        },
        raising=False,
    )
    obs = client.post("/api/trial", json={"trial_id": trial_id, "decision": "observe"})
    assert obs.status_code == 200 and obs.json["observations"][0]["activation"] == "active"

    live_ops: list[str] = []

    def fake_live(op, payload, **kw):
        live_ops.append(op)
        if op == "review_recovery":
            return {
                "plan": {
                    "connector": CONNECTOR, "connected": True, "active": True,
                    "edid_sha256": digest(lg_g4_raw), "override_sha256": digest(lg_g4_raw),
                    "activation_issue": None, "action": "restore",
                    "backup_path": backup_path, "metadata_sha256": "c" * 64,
                    "restore_edid_sha256": digest(lg_g4_raw), "restore_override_sha256": None,
                    "snapshot_ready": True, "verify_returned": False,
                },
                "status_endpoint": None,
            }
        return {"backup_path": backup_path, "edid_sha256": digest(lg_g4_raw), "override_sha256": None}

    monkeypatch.setattr(_polkit, "invoke_live_recovery_helper", fake_live)
    rec_dry = client.post(
        "/api/trial/recovery",
        json={"trial_id": trial_id, "connector": CONNECTOR, "action": "restore", "dry_run": True},
    )
    assert rec_dry.status_code == 200 and live_ops == ["review_recovery"]
    rec_ok = client.post(
        "/api/trial/recovery",
        json={
            "trial_id": trial_id, "connector": CONNECTOR, "action": "restore",
            "confirm": True, "review_sha256": rec_dry.json["review_sha256"],
        },
    )
    assert rec_ok.status_code == 200
    assert live_ops == ["review_recovery", "restore_override"]


def test_origin_null_mismatch_and_stop_server_launch_copy(app, client, lg_g4_raw):
    # Omitted Origin passes local checks.
    omitted = client.post("/api/diff", json={"original_hex": lg_g4_raw.hex(), "modified_hex": lg_g4_raw.hex()})
    assert omitted.status_code == 200

    # Origin: null reports null origin without claiming "omitted" or advising reload/re-launch.
    null_origin = client.post(
        "/api/diff",
        json={"original_hex": lg_g4_raw.hex(), "modified_hex": lg_g4_raw.hex()},
        headers={"Origin": "null"},
    )
    assert null_origin.status_code == 403
    null_msg = null_origin.json["error"]
    assert "Origin: null" in null_msg and "omitted" not in null_msg.lower()
    assert "reloading alone will not fix" in null_msg.lower()

    # Cross-origin mismatch reports a different origin.
    mismatch = client.post(
        "/api/diff",
        json={"original_hex": lg_g4_raw.hex(), "modified_hex": lg_g4_raw.hex()},
        headers={"Origin": "http://localhost:9999"},
    )
    assert mismatch.status_code == 403
    assert "different origin" in mismatch.json["error"].lower()
    assert "omitted" not in mismatch.json["error"].lower()

    # Unsigned session and invalid launch token tell desktop users to Stop server first.
    anon = local_client(app)
    unsigned = anon.get("/api/connectors")
    assert unsigned.status_code == 401 and "Stop server" in unsigned.json["error"]
    csrf = anon.get("/api/csrf-token").json["csrf_token"]
    bad_login = anon.post("/api/login", json={"token": "wrong"}, headers={"X-CSRF-Token": csrf})
    assert bad_login.status_code == 401 and "Stop server" in bad_login.json["error"]


def test_http_validation_and_lockdown_messages_are_plain_english(client, monkeypatch, lg_g4_raw):
    from edid_wizard._errors import LockdownActiveError
    from edid_wizard.web import _http

    extra = client.post("/api/diff", json={"original_hex": lg_g4_raw.hex(), "modified_hex": lg_g4_raw.hex(), "x": 1})
    assert extra.status_code == 400 and "Unexpected field" not in extra.json["error"]
    assert "'" not in extra.json["error"]

    missing = client.post("/api/diff", json={"original_hex": lg_g4_raw.hex()})
    assert missing.status_code == 400 and "original_hex" not in missing.json["error"]

    bad_hex = client.post("/api/parse", json={"edid_hex": "zz"})
    assert bad_hex.status_code == 400 and "edid_hex" not in bad_hex.json["error"]

    unconfirmed = client.post("/api/unpersist", json={
        "connector": CONNECTOR, "installation_id": "a" * 32, "confirm": False,
    })
    assert unconfirmed.status_code == 400 and "confirm=true" not in unconfirmed.json["error"]

    status_lock, data_lock = _http.failure(
        LockdownActiveError("systemd blocked by kernel_lockdown. Preview --method=firmware instead.")
    )
    assert status_lock == 403 and data_lock["code"] == "kernel_lockdown"
    assert "kernel_lockdown" not in data_lock["error"]
    assert "--method=firmware" not in data_lock["error"]
    assert "lockdown" in data_lock["error"].lower() and "firmware" in data_lock["error"].lower()

    # Complete-file import preserves format_empty_edid_error on _EmptyEdid.
    payload = device_delivery(client, monkeypatch, lg_g4_raw)
    monkeypatch.setattr(
        "edid_wizard.web.app.read_edid_from_drm",
        lambda conn: (_ for _ in ()).throw(system._EmptyEdid(f"EDID file is empty for connector: {conn}")),
    )
    monkeypatch.setattr("edid_wizard.web.app.system.connector_connected", lambda conn: True)
    complete = client.post("/api/import", data=_complete_upload(payload, lg_g4_raw))
    assert complete.status_code == 409
    assert "as connected, but its EDID data is empty" in complete.json["error"]


def test_override_status_403_includes_connection_status_and_sudo_metadata(client, monkeypatch):
    import os

    from edid_wizard import _polkit
    from edid_wizard._polkit_contract import PolkitStatus

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: False)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: PolkitStatus(available=False, reason="policy_missing"))
    monkeypatch.setattr(
        system, "override_status", lambda connector, **kw: (_ for _ in ()).throw(PermissionError("0700 debugfs")),
    )
    monkeypatch.setattr("edid_wizard.web.app.system.connector_connected", lambda conn: True)

    resp = client.post("/api/override-status", json={"connector": CONNECTOR})
    assert resp.status_code == 403
    data = resp.get_json()
    assert data["needs_sudo"] is True
    assert data["polkit_reason"] == "policy_missing"
    assert data["polkit_detail"]
    assert f"override-status {CONNECTOR}" in data["command"]
    assert data["connected"] is True
    assert data["connection_status"] == "connected"
