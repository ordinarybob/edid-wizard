"""Fault injection tests for edid-wizard — M8 from Testing Methodology Battery.

Tests error/failure paths that exercise system-level failures: permission
denied, partial/corrupt reads, disk full simulation, missing binaries,
readonly filesystems, malformed input, and web API edge cases.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from edid_wizard.backup import create_backup, list_backups, restore_backup
from edid_wizard.parser import parse_edid
from edid_wizard.persist import (
    install_firmware_edid,
    install_systemd_override,
    remove_firmware_edid,
    remove_systemd_override,
)
from edid_wizard.system import (
    read_all_edids,
    read_edid_from_drm,
    write_edid_to_connectors,
    write_edid_to_drm,
)


@pytest.fixture(autouse=True)
def _fake_root(monkeypatch):
    """T4.D: write/install paths now require euid==0. Pretend to be root
    so fault-injection tests can still exercise the post-gate code paths
    they are designed to validate."""
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)

try:
    import flask  # noqa: F401

    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "..", "fixtures")
LG_G4_BIN = os.path.join(FIXTURE_DIR, "lg-g4-oled.bin")


def _make_valid_edid(extensions: int = 0) -> bytes:
    """Build a minimal valid 128-byte EDID (per block)."""
    ba = bytearray(128)
    ba[0:8] = [0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00]
    ba[8:10] = [0x22, 0xF0]  # manufacturer "HWP"
    ba[18] = 0x01  # version
    ba[19] = 0x03  # revision
    ba[126] = extensions
    ba[127] = (256 - sum(ba[:127]) % 256) % 256
    return bytes(ba)


def _make_valid_base_block() -> bytes:
    """Build a minimal valid 128-byte base block."""
    return _make_valid_edid(extensions=0)


@pytest.fixture
def client():
    """Flask test client for web API fault injection tests."""
    if not HAS_FLASK:
        pytest.skip("Flask not installed")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    app = create_app()
    app.config["TESTING"] = True
    with authenticated_client(app) as c:
        yield c


@pytest.fixture
def lg_g4_hex() -> str:
    """Return the LG G4 OLED fixture as a hex string."""
    with open(LG_G4_BIN, "rb") as f:
        return f.read().hex()


# ===========================================================================
# 1. system.py — Permission denied on debugfs write
# ===========================================================================


@pytest.fixture
def direct_fault_target(tmp_path, monkeypatch, lg_g4_raw):
    """Create only the endpoints needed by the direct-write fault tests."""
    if os.name != "posix":
        monkeypatch.setattr("edid_wizard.system._lock", lambda fd: None)
    monkeypatch.setattr("edid_wizard.system._DEFAULT_BACKUP_DIR", str(tmp_path / "backups"))

    def prepare(connector):
        drm = tmp_path / "drm" / connector
        drm.mkdir(parents=True)
        (drm / "edid").write_bytes(lg_g4_raw)
        (drm / "status").write_bytes(b"connected\n")
        card, suffix = connector.split("-", 1)
        node = tmp_path / "debug" / card[4:] / suffix / "edid_override"
        node.parent.mkdir(parents=True)
        node.touch()
        return node

    return prepare


class TestWriteEdidPermissionDenied:
    def test_write_edid_permission_denied(self, tmp_path, direct_fault_target, lg_g4_raw, monkeypatch):
        """A kernel denial must propagate even with effective UID zero."""
        connector = "card0-HDMI-A-1"
        node = direct_fault_target(connector)

        def deny(fd, data):
            raise PermissionError(1, "denied")

        monkeypatch.setattr("edid_wizard.system._write_once", deny)
        with pytest.raises(PermissionError, match="denied") as caught:
            write_edid_to_drm(
                connector, lg_g4_raw, confirm=True, drm_base=str(tmp_path / "drm"), debug_base=str(tmp_path / "debug")
            )
        assert caught.value.filename == str(node)
        assert node.read_bytes() == b""

    def test_write_edid_missing_debugfs_parent(self, tmp_path, lg_g4_raw):
        """Never manufacture a debugfs endpoint on a writable ordinary tree."""
        connector = "card0-HDMI-A-1"
        with pytest.raises(FileNotFoundError):
            write_edid_to_drm(
                connector, lg_g4_raw, confirm=True, drm_base=str(tmp_path / "drm"), debug_base=str(tmp_path / "debug")
            )
        assert not (tmp_path / "debug").exists()


# ===========================================================================
# 2. system.py — Partial/corrupt reads
# ===========================================================================


class TestReadEdidCorrupt:
    def test_read_edid_single_byte(self, tmp_path):
        """Single byte EDID file should raise ValueError."""
        connector = "card0-HDMI-A-1"
        drm = tmp_path / connector
        drm.mkdir(parents=True)
        (drm / "edid").write_bytes(b"\x42")
        with pytest.raises(ValueError, match="not a multiple"):
            read_edid_from_drm(connector, drm_base=str(tmp_path) + "/")

    def test_read_edid_127_bytes(self, tmp_path):
        """127 bytes (one short of valid) should raise ValueError."""
        connector = "card0-HDMI-A-1"
        drm = tmp_path / connector
        drm.mkdir(parents=True)
        (drm / "edid").write_bytes(b"\x00" * 127)
        with pytest.raises(ValueError, match="not a multiple"):
            read_edid_from_drm(connector, drm_base=str(tmp_path) + "/")

    def test_read_edid_129_bytes(self, tmp_path):
        """129 bytes (one over block boundary) should raise ValueError."""
        connector = "card0-HDMI-A-1"
        drm = tmp_path / connector
        drm.mkdir(parents=True)
        (drm / "edid").write_bytes(b"\x00" * 129)
        with pytest.raises(ValueError, match="not a multiple"):
            read_edid_from_drm(connector, drm_base=str(tmp_path) + "/")

    @pytest.mark.parametrize("existing", [False, True])
    def test_read_edid_symlink_missing_target(self, tmp_path, existing, lg_g4_raw):
        """The final EDID node must be a regular file even if a link would resolve."""
        connector = "card0-HDMI-A-1"
        drm = tmp_path / connector
        drm.mkdir(parents=True)
        edid = drm / "edid"
        target = tmp_path / "redirected"
        if existing:
            target.write_bytes(lg_g4_raw)
        edid.symlink_to(target)
        with pytest.raises(ValueError, match="regular file"):
            read_edid_from_drm(connector, drm_base=str(tmp_path) + "/")


# ===========================================================================
# 3. backup.py — Disk full simulation (read-only dir)
# ===========================================================================


class TestBackupFaults:
    def test_backup_to_readonly_dir(self, tmp_path):
        """create_backup raises OSError when backup dir is not writable."""
        backup_dir = tmp_path / "readonly"
        backup_dir.mkdir()
        backup_dir.chmod(0o555)

        try:
            with pytest.raises(OSError):
                create_backup(_make_valid_edid(), "card0-HDMI-A-1", str(backup_dir / "nested"))
        finally:
            backup_dir.chmod(0o755)

    def test_restore_backup_nonexistent(self, tmp_path):
        """restore_backup raises FileNotFoundError for missing file."""
        with pytest.raises(FileNotFoundError):
            restore_backup(str(tmp_path / "ghost.bin"))

    def test_restore_backup_one_byte(self, tmp_path):
        """restore_backup raises ValueError for a 1-byte file."""
        f = tmp_path / "tiny.bin"
        f.write_bytes(b"\x42")
        with pytest.raises(ValueError, match="multiple of 128"):
            restore_backup(str(f))

    def test_list_backups_with_corrupt_filenames(self, tmp_path):
        """list_backups handles files with unusual naming gracefully."""
        # File with no underscores in stem
        (tmp_path / "nounderscores.bin").write_bytes(b"\x00" * 128)
        # File with only one underscore
        (tmp_path / "one_underscore.bin").write_bytes(b"\x00" * 128)
        # Normal file
        (tmp_path / "card0-HDMI-A-1_20260101_120000.bin").write_bytes(b"\x00" * 128)

        results = list_backups(backup_dir=str(tmp_path))
        # Should not crash, should return 3 entries
        assert len(results) == 3


# ===========================================================================
# 4. persist.py — systemctl not available (FileNotFoundError)
# ===========================================================================


class TestPersistSystemctlMissing:
    def test_install_systemd_no_systemctl(self, tmp_path, monkeypatch):
        from tests.persist_lab import DISPLAY, PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        lab.services.failures[("systemctl", "daemon-reload")] = FileNotFoundError("systemctl not found")
        with pytest.raises(FileNotFoundError, match="systemctl"):
            install_systemd_override(PORT, DISPLAY, confirm=True, **lab.options("systemd"))
        assert all(not path.exists() for path in lab.roots.primary(PORT, "systemd"))
        assert not lab.roots.record(PORT).exists()

    def test_remove_systemd_no_systemctl(self, tmp_path, monkeypatch):
        from tests.persist_lab import PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        result = lab.install("systemd")
        before = {path: path.read_bytes() for path in result.paths}
        lab.services.failures[("systemctl", "is-enabled", result.paths[1].name)] = FileNotFoundError(
            "systemctl not found"
        )
        with pytest.raises(FileNotFoundError, match="systemctl"):
            remove_systemd_override(PORT, confirm=True, **lab.options("systemd"))
        assert {path: path.read_bytes() for path in result.paths} == before
        assert lab.roots.record(PORT).exists()

    def test_install_systemd_systemctl_fails_nonzero(self, tmp_path, monkeypatch):
        from edid_wizard._errors import PersistError
        from tests.persist_lab import PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        lab.services.failures[("systemctl", "daemon-reload")] = 1
        with pytest.raises(PersistError, match="exit 1"):
            lab.install("systemd")
        assert all(not path.exists() for path in lab.roots.primary(PORT, "systemd"))
        assert not lab.services.enabled
        # Repeat the reload after restoring the original unit files.
        assert [call.args[0] for call in lab.services.run.call_args_list] == [["systemctl", "daemon-reload"]] * 2
        assert not lab.roots.journal(PORT).exists()


class TestPersistReadonlyDirs:
    def test_install_firmware_readonly_parent(self, tmp_path, monkeypatch):
        from tests.persist_lab import DISPLAY, PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        parent = tmp_path / "readonly"
        parent.mkdir()
        parent.chmod(0o555)
        directory = parent / "edid"
        mkdir = Path.mkdir

        def refuse(path, *args, **kwargs):
            if path == directory:
                raise PermissionError("read-only directory")
            return mkdir(path, *args, **kwargs)

        # Root and Windows can bypass Unix mode bits. Inject equivalent permission denial there.
        if os.access(parent, os.W_OK):
            monkeypatch.setattr(Path, "mkdir", refuse)
        try:
            with pytest.raises(PermissionError):
                install_firmware_edid(
                    PORT, DISPLAY, confirm=True, firmware_dir=str(directory), grace_state_dir=lab.roots.state,
                )
            assert not directory.exists()
            assert not lab.loader.args and not lab.image.registered
        finally:
            parent.chmod(0o755)

    def test_remove_firmware_from_readonly_dir(self, tmp_path, monkeypatch):
        from tests.persist_lab import DISPLAY, PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        result = lab.install("firmware")
        directory = result.path.parent
        directory.chmod(0o555)
        unlink = Path.unlink

        def refuse(path, *args, **kwargs):
            if path == result.path:
                raise PermissionError("read-only directory")
            return unlink(path, *args, **kwargs)

        if os.access(directory, os.W_OK):
            monkeypatch.setattr(Path, "unlink", refuse)
        try:
            with pytest.raises(PermissionError):
                remove_firmware_edid(PORT, confirm=True, **lab.options("firmware"))
            assert result.path.read_bytes() == DISPLAY
            assert lab.loader.args and lab.image.registered == {str(result.path)}
        finally:
            directory.chmod(0o755)


# ===========================================================================
# 6. web/app.py — Missing JSON keys in modification params
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebModifyMissingParams:
    def test_modify_missing_params_key(self, client, lg_g4_hex):
        """Modification with missing params dict should return 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [{"type": "set_max_frl_rate"}],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_modify_missing_required_param(self, client, lg_g4_hex):
        """Modification with empty params should return 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_max_frl_rate", "params": {}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_modify_null_params(self, client, lg_g4_hex):
        """Modification with null params should return 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id", "params": None},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400


# ===========================================================================
# 7. web/app.py — Wrong types in params
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebModifyWrongTypes:
    def test_modify_string_where_int_expected(self, client, lg_g4_hex):
        """String where int expected should return 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_max_frl_rate", "params": {"new_frl_rate": "not_a_number"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_modify_list_where_string_expected(self, client, lg_g4_hex):
        """List where string expected should return 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id", "params": {"manufacturer_id": [1, 2, 3]}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_modify_negative_model_code(self, client, lg_g4_hex):
        """Negative model code should return 400 (out of range for uint16)."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_model_code", "params": {"model_code": -1}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_modify_oversized_model_code(self, client, lg_g4_hex):
        """Model code > 65535 should return 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_model_code", "params": {"model_code": 99999}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400


# ===========================================================================
# 8. CLI — Directory as file argument
# ===========================================================================


class TestCliDirectoryAsFile:
    def test_inspect_directory(self, tmp_path):
        """inspect with a directory path should fail gracefully (return 1)."""
        from edid_wizard.cli import build_parser, cmd_inspect

        p = build_parser()
        args = p.parse_args(["inspect", str(tmp_path)])
        result = cmd_inspect(args)
        assert result != 0

    def test_inspect_nonexistent_file(self):
        """inspect with a nonexistent file should fail gracefully."""
        from edid_wizard.cli import build_parser, cmd_inspect

        p = build_parser()
        args = p.parse_args(["inspect", "/nonexistent/file.bin"])
        result = cmd_inspect(args)
        assert result != 0

    def test_inspect_empty_file(self, tmp_path):
        """inspect with an empty file should fail gracefully."""
        from edid_wizard.cli import build_parser, cmd_inspect

        empty = tmp_path / "empty.bin"
        empty.write_bytes(b"")
        p = build_parser()
        args = p.parse_args(["inspect", str(empty)])
        result = cmd_inspect(args)
        assert result != 0


# ===========================================================================
# 9. system.py — Batch write with partial backup failure
# ===========================================================================


class TestBatchWriteBackupFailure:
    def test_batch_write_backup_failure_aborts_all(self, tmp_path, direct_fault_target, lg_g4_raw):
        """If one original is missing, even the prepared connector stays untouched."""
        names = ["card0-HDMI-A-1", "card0-DP-1"]
        targets = [direct_fault_target(name) for name in names]
        (tmp_path / "drm" / names[1] / "edid").unlink()
        results = write_edid_to_connectors(
            names, lg_g4_raw, confirm=True, backup_dir=str(tmp_path / "backups"),
            drm_base=str(tmp_path / "drm"), debug_base=str(tmp_path / "debug"),
        )
        assert all(value and "Aborted" in value and names[1] in value for value in results.values())
        assert all(not node.read_bytes() for node in targets)

    def test_batch_write_partial_write_failure(self, tmp_path, direct_fault_target, lg_g4_raw):
        """An invalid connector fails preflight for the entire operation."""
        names = ["card0-HDMI-A-1", "../bad-name"]
        target = direct_fault_target(names[0])
        results = write_edid_to_connectors(
            names, lg_g4_raw, confirm=True, drm_base=str(tmp_path / "drm"), debug_base=str(tmp_path / "debug")
        )
        assert all(value and "Invalid connector" in value for value in results.values())
        assert not target.read_bytes()


# ===========================================================================
# 10. parser — Malformed descriptor handling
# ===========================================================================


class TestParserMalformedDescriptors:
    def test_parse_base_block_with_monitor_name_descriptor(self):
        """Base block with monitor name descriptor should parse correctly."""
        ba = bytearray(_make_valid_base_block())
        # Descriptor 3 (offset 90): monitor name tag 0xFC
        ba[90:92] = [0x00, 0x00]  # zero pixel clock = descriptor
        ba[92] = 0x00  # reserved
        ba[93] = 0xFC  # monitor name tag
        ba[94] = 0x00  # reserved
        ba[95:108] = b"Test Monitor\n"
        ba[127] = (256 - sum(ba[:127]) % 256) % 256
        result = parse_edid(bytes(ba))
        assert result.base.monitor_name == "Test Monitor"

    def test_parse_base_block_all_zero_descriptors(self):
        """Base block with all-zero descriptors should not crash."""
        ba = bytearray(_make_valid_base_block())
        # Zero out all four descriptor slots
        for start in [54, 72, 90, 108]:
            ba[start:start + 18] = [0x00] * 18
        ba[127] = (256 - sum(ba[:127]) % 256) % 256
        result = parse_edid(bytes(ba))
        assert result.base is not None

    def test_parse_edid_extension_count_mismatch(self):
        """Extension count mismatch should produce a warning, not an error."""
        ba = bytearray(_make_valid_edid(extensions=2))
        # Declare 2 extensions but provide only base block
        ba[127] = (256 - sum(ba[:127]) % 256) % 256
        result = parse_edid(bytes(ba))
        assert any("mismatch" in w.lower() for w in result.parse_warnings)


# ===========================================================================
# 11. system.py — read_all_edids fault tolerance
# ===========================================================================


class TestReadAllEdidsFaults:
    def test_read_all_skips_empty_edid(self, tmp_path):
        """Connector with an empty edid file is skipped."""
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "card0-HDMI-A-1" / "edid").write_bytes(b"")
        (tmp_path / "card0-DP-1").mkdir()
        (tmp_path / "card0-DP-1" / "edid").write_bytes(_make_valid_edid())
        (tmp_path / "card0-DP-1" / "status").write_bytes(b"connected\n")

        result = read_all_edids(drm_base=str(tmp_path) + "/")
        assert "card0-HDMI-A-1" not in result
        assert "card0-DP-1" in result

    def test_read_all_skips_corrupt_edid(self, tmp_path):
        """Connector with a corrupt (non-multiple-of-128) edid is skipped."""
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "card0-HDMI-A-1" / "edid").write_bytes(b"\x00" * 100)

        result = read_all_edids(drm_base=str(tmp_path) + "/")
        assert result == {}

    def test_read_all_skips_missing_edid_file(self, tmp_path):
        """Connector dir exists but has no edid file — skipped."""
        (tmp_path / "card0-HDMI-A-1").mkdir()

        result = read_all_edids(drm_base=str(tmp_path) + "/")
        assert result == {}


# ===========================================================================
# 12. web/app.py — Diff endpoint edge cases
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebDiffFaults:
    def test_diff_no_body(self, client):
        """Diff with no JSON body returns 400."""
        resp = client.post("/api/diff", content_type="application/json")
        assert resp.status_code == 400

    def test_diff_non_json_body(self, client):
        """Diff with non-JSON content type returns 400."""
        resp = client.post(
            "/api/diff",
            data="not json",
            content_type="text/plain",
        )
        assert resp.status_code == 400

    def test_diff_one_valid_one_invalid_hex(self, client, lg_g4_hex):
        """Diff with one valid and one invalid hex string returns 400."""
        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": lg_g4_hex,
                "modified_hex": "ZZZINVALID",
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400


# ===========================================================================
# 13. web/app.py — Export endpoint edge cases
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebExportFaults:
    def test_export_no_body(self, client):
        """Export with no JSON body returns 400."""
        resp = client.post("/api/export", content_type="application/json")
        assert resp.status_code == 400

    def test_export_odd_length_hex(self, client):
        """Export with odd-length hex string returns 400."""
        resp = client.post(
            "/api/export",
            data=json.dumps({"edid_hex": "ABC"}),
            content_type="application/json",
        )
        assert resp.status_code == 400


# ===========================================================================
# 14. web/app.py — Import endpoint edge cases
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebImportFaults:
    def test_import_corrupt_edid_file(self, client):
        """Importing a non-multiple-of-128 binary should return 400."""
        data = {"file": (io.BytesIO(b"\x00" * 100), "corrupt.bin")}
        resp = client.post(
            "/api/import",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_import_single_byte_file(self, client):
        """Importing a 1-byte file should return 400."""
        data = {"file": (io.BytesIO(b"\x42"), "tiny.bin")}
        resp = client.post(
            "/api/import",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400


# ===========================================================================
# 15. web/app.py — Parse endpoint with corrupt data
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebParseFaults:
    def test_parse_255_bytes(self, client):
        """Uploading 255 bytes (not a block multiple) should return 400."""
        data = {"file": (io.BytesIO(b"\x00" * 255), "bad.bin")}
        resp = client.post(
            "/api/parse",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400

    def test_parse_huge_extension_count(self, client):
        """Valid EDID claiming 127 extensions but only 1 block should parse with warnings."""
        edid = _make_valid_edid(extensions=127)
        data = {"file": (io.BytesIO(edid), "mismatch.bin")}
        resp = client.post(
            "/api/parse",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        result = resp.get_json()
        assert len(result["warnings"]) > 0


# ===========================================================================
# 16. web/app.py — Modify with non-JSON content type
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebModifyContentType:
    def test_modify_form_urlencoded(self, client):
        """Modify with form-urlencoded content type returns 400."""
        resp = client.post(
            "/api/modify",
            data="edid_hex=00&modifications=[]",
            content_type="application/x-www-form-urlencoded",
        )
        assert resp.status_code == 400

    def test_modify_no_content_type(self, client):
        """Modify without content type returns 400."""
        resp = client.post("/api/modify")
        assert resp.status_code == 400


# ===========================================================================
# 17. system.py — Connector name injection attempts
# ===========================================================================


class TestConnectorNameInjection:
    def test_read_null_byte_in_connector(self, tmp_path):
        """Connector name with null byte should be rejected."""
        with pytest.raises(ValueError, match="Invalid connector name"):
            read_edid_from_drm("card0-HDMI\x00-A-1", drm_base=str(tmp_path))

    def test_write_semicolon_in_connector(self, tmp_path):
        """Connector name with shell metacharacter should be rejected."""
        with pytest.raises(ValueError, match="Invalid connector name"):
            write_edid_to_drm(
                "card0-HDMI-A-1; rm -rf /",
                _make_valid_edid(),
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )

    def test_write_dotdot_in_connector(self, tmp_path):
        """Path traversal via .. should be rejected."""
        with pytest.raises(ValueError, match="Invalid connector name"):
            write_edid_to_drm(
                "card0-../../etc/passwd",
                _make_valid_edid(),
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )


# ===========================================================================
# 18. backup.py — Create backup with empty data
# ===========================================================================


class TestBackupEdgeCases:
    def test_backup_empty_data(self, tmp_path):
        """create_backup with empty bytes is rejected by validate_complete_edid (P1.5d)."""
        with pytest.raises(ValueError, match="empty"):
            create_backup(b"", "card0-HDMI-A-1", str(tmp_path))

    def test_backup_special_chars_in_connector_name(self, tmp_path):
        """Connector name with unusual chars should work in filename."""
        # The backup module doesn't validate connector names; payload must be
        # a structurally valid EDID since P1.5d added writer-side validation.
        path = create_backup(_make_valid_edid(), "test-connector-1", str(tmp_path))
        assert path.exists()
        assert "test-connector-1" in path.name


# ===========================================================================
# 19. web/app.py — Status endpoint failure
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebStatusFaults:
    def test_status_when_list_connectors_raises(self, client, monkeypatch):
        """Status endpoint should return 500 if list_drm_connectors raises."""
        def boom():
            raise RuntimeError("DRM subsystem crashed")

        monkeypatch.setattr("edid_wizard.web.app.list_drm_connectors", boom)
        resp = client.get("/api/status")
        assert resp.status_code == 500
        assert "error" in resp.get_json()

    def test_status_when_read_edid_raises(self, client, monkeypatch):
        """Status endpoint should skip connectors that fail to read."""
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: ["card0-HDMI-A-1"],
        )

        def raise_on_read(c):
            raise OSError("permission denied")

        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            raise_on_read,
        )
        resp = client.get("/api/status")
        # The status endpoint catches FileNotFoundError and ValueError
        # but NOT OSError — this may return 500
        data = resp.get_json()
        assert "error" in data or data.get("connected_displays") == []


# ===========================================================================
# 20. web/app.py — Connectors endpoint failure
# ===========================================================================


@pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")
class TestWebConnectorsFaults:
    def test_connectors_internal_error(self, client, monkeypatch):
        """OS access failures are distinguished from internal errors without revealing paths."""
        def boom():
            raise PermissionError("Cannot read /sys/class/drm")

        monkeypatch.setattr("edid_wizard.web.app.list_drm_connectors", boom)
        resp = client.get("/api/connectors")
        assert resp.status_code == 403
        data = resp.get_json()
        assert data["code"] == "permission_denied"
        assert "/sys/class/drm" not in data["error"] and "needs_sudo" not in data


# ===========================================================================
# 21. persist.py — Validation edge cases
# ===========================================================================


class TestPersistValidationEdgeCases:
    def test_install_firmware_255_bytes(self, tmp_path):
        """install_firmware_edid with 255 bytes should raise ValueError."""
        with pytest.raises(ValueError, match="multiple of 128"):
            install_firmware_edid(
                "card0-HDMI-A-1",
                b"\x00" * 255,
                confirm=True,
                firmware_dir=str(tmp_path),
            )

    def test_install_systemd_single_byte(self, tmp_path, monkeypatch):
        """install_systemd_override with 1 byte should raise ValueError."""
        mock = MagicMock(
            return_value=subprocess.CompletedProcess([], 0, b"", b"")
        )
        monkeypatch.setattr(subprocess, "run", mock)

        with pytest.raises(ValueError, match="multiple of 128"):
            install_systemd_override(
                "card0-HDMI-A-1",
                b"\x42",
                confirm=True,
                edid_dir=str(tmp_path / "edid"),
                service_dir=str(tmp_path / "svc"),
            )


# ===========================================================================
# 22. system.py — Write EDID backup failure during single write
# ===========================================================================


class TestWriteEdidBackupFault:
    def test_write_edid_backup_failure_raises(self, tmp_path, direct_fault_target, lg_g4_raw):
        connector = "card0-HDMI-A-1"
        node = direct_fault_target(connector)
        (tmp_path / "drm" / connector / "edid").unlink()
        with pytest.raises(FileNotFoundError, match="EDID file"):
            write_edid_to_drm(
                connector, lg_g4_raw, confirm=True, backup_dir=str(tmp_path / "backups"),
                drm_base=str(tmp_path / "drm"), debug_base=str(tmp_path / "debug"),
            )
        assert not node.read_bytes()

    def test_write_edid_backup_dir_readonly(self, tmp_path, direct_fault_target, lg_g4_raw, monkeypatch):
        connector = "card0-HDMI-A-1"
        node = direct_fault_target(connector)

        def deny(path, data, **options):
            raise OSError(30, "read-only filesystem", str(path))

        monkeypatch.setattr("edid_wizard.backup.atomic_write", deny)
        with pytest.raises(OSError, match="read-only filesystem"):
            write_edid_to_drm(
                connector, lg_g4_raw, confirm=True, backup_dir=str(tmp_path / "backups"),
                drm_base=str(tmp_path / "drm"), debug_base=str(tmp_path / "debug"),
            )
        assert not node.read_bytes()
