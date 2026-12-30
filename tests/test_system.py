"""Tests for edid_wizard.system — Phase 6: System integration."""

import os

import pytest

from edid_wizard import system
from edid_wizard.system import (
    list_drm_connectors,
    read_all_edids,
    read_edid_from_drm,
    require_root,
    write_edid_to_connectors,
    write_edid_to_drm,
)


@pytest.fixture(autouse=True)
def _fake_root(monkeypatch, tmp_path):
    """T4.D: tests run as the developer (euid != 0) but the production
    write paths now refuse to run without root. Pretend to be root by
    default so the historical hardware-path tests still exercise the
    write code. Individual tests opt out by re-patching ``os.geteuid``
    inside their own body (see :class:`TestRequireRootGate`)."""
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(tmp_path / "direct-backups"))
    if os.name != "posix":
        monkeypatch.setattr(system, "_lock", lambda fd: None)


def _make_valid_edid(n_blocks: int = 1) -> bytes:
    """Build a structurally valid EDID payload of n_blocks * 128 bytes.

    Satisfies validate_complete_edid: correct header magic, correct
    extension count at byte 126, and per-block checksums summing to 0.
    The display offers 640x480 at 60 Hz. Additional blocks are empty CTA extensions.
    """
    assert n_blocks >= 1
    base = bytearray(128)
    # Header magic: 00 FF FF FF FF FF FF 00
    base[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    base[8:10] = b"\x22\xf0"
    base[18:20] = b"\x01\x03"
    base[35] = 0x20
    base[38:54] = b"\x01\x01" * 8
    base[126] = n_blocks - 1  # extension count
    # Checksum: byte 127 makes block sum to 0 mod 256
    base[127] = (-sum(base[:127])) & 0xFF
    payload = bytes(base)
    for _ in range(n_blocks - 1):
        ext = bytearray(128)
        ext[:4] = b"\x02\x03\x04\x00"
        ext[127] = (-sum(ext[:127])) & 0xFF
        payload += bytes(ext)
    return payload


FAKE_EDID_128 = _make_valid_edid(1)
FAKE_EDID_256 = _make_valid_edid(2)


def _target(root, name, *, flat=False):
    card, suffix = name.split("-", 1)
    drm = (root if flat else root / "drm") / name
    drm.mkdir(parents=True, exist_ok=True)
    (drm / "edid").write_bytes(FAKE_EDID_128)
    (drm / "status").write_text("connected\n")
    node = root / "debug" / card[4:] / suffix / "edid_override"
    node.parent.mkdir(parents=True, exist_ok=True)
    node.touch()
    return node


class TestListConnectors:
    def test_finds_dirs(self, tmp_path):
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "card1-DP-2").mkdir()
        result = list_drm_connectors(drm_base=str(tmp_path))
        assert result == ["card0-HDMI-A-1", "card1-DP-2"]

    def test_empty_dir(self, tmp_path):
        result = list_drm_connectors(drm_base=str(tmp_path))
        assert result == []

    def test_missing_dir(self, tmp_path):
        result = list_drm_connectors(drm_base=str(tmp_path / "nonexistent"))
        assert result == []

    def test_ignores_non_connector_dirs(self, tmp_path):
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "version").mkdir()
        (tmp_path / "some-random-file").touch()
        result = list_drm_connectors(drm_base=str(tmp_path))
        assert result == ["card0-HDMI-A-1"]

    def test_sorted(self, tmp_path):
        (tmp_path / "card1-DP-2").mkdir()
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "card0-DP-1").mkdir()
        result = list_drm_connectors(drm_base=str(tmp_path))
        assert result == ["card0-DP-1", "card0-HDMI-A-1", "card1-DP-2"]


class TestReadEdid:
    def test_success(self, tmp_path):
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(FAKE_EDID_128)
        (conn_dir / "status").write_bytes(b"connected\n")
        result = read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))
        assert result == FAKE_EDID_128

    def test_256_bytes(self, tmp_path):
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(FAKE_EDID_256)
        (conn_dir / "status").write_bytes(b"connected\n")
        result = read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))
        assert result == FAKE_EDID_256

    def test_missing_connector(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))

    def test_empty_file(self, tmp_path):
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(b"")
        with pytest.raises(ValueError, match="empty"):
            read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))

    def test_bad_length(self, tmp_path):
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(b"\x00" * 100)
        with pytest.raises(ValueError, match="not a multiple"):
            read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))

    def test_path_traversal(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid connector name"):
            read_edid_from_drm("../etc/passwd", drm_base=str(tmp_path))


class TestWriteEdid:
    def test_no_confirm_raises(self, tmp_path):
        with pytest.raises(ValueError, match="confirm=True"):
            write_edid_to_drm(
                "card0-HDMI-A-1", FAKE_EDID_128, drm_base=str(tmp_path), debug_base=str(tmp_path / "debug"),
            )

    def test_validates_data_length(self, tmp_path):
        with pytest.raises(ValueError, match="not a multiple"):
            write_edid_to_drm(
                "card0-HDMI-A-1",
                b"\x00" * 100,
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )

    def test_validates_empty_data(self, tmp_path):
        with pytest.raises(ValueError, match="not be empty"):
            write_edid_to_drm(
                "card0-HDMI-A-1",
                b"",
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )

    def test_path_traversal_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid connector name"):
            write_edid_to_drm(
                "../etc/passwd",
                FAKE_EDID_128,
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )

    def test_backup_created(self, tmp_path):
        drm_base = tmp_path / "drm"
        _target(tmp_path, "card0-HDMI-A-1")

        debug_base = tmp_path / "debug"
        backup_dir = tmp_path / "backups"

        write_edid_to_drm(
            "card0-HDMI-A-1",
            FAKE_EDID_256,
            confirm=True,
            backup_dir=str(backup_dir),
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )

        backup_files = list(backup_dir.glob("*.bin"))
        assert len(backup_files) == 1
        assert backup_files[0].name.startswith("card0-HDMI-A-1_")
        assert backup_files[0].read_bytes() == FAKE_EDID_128

    def test_backup_dir_tilde_expanded(self, tmp_path, monkeypatch):
        """Backup dir with ~ is expanded to real home directory."""
        drm_base = tmp_path / "drm"
        _target(tmp_path, "card0-HDMI-A-1")

        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))

        debug_base = tmp_path / "debug"

        write_edid_to_drm(
            "card0-HDMI-A-1",
            FAKE_EDID_256,
            confirm=True,
            backup_dir="~/edid-backups",
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )

        expanded_dir = fake_home / "edid-backups"
        assert expanded_dir.exists(), "Backup should be in ~/edid-backups, not literal ~"
        backup_files = list(expanded_dir.glob("*.bin"))
        assert len(backup_files) == 1
        assert backup_files[0].read_bytes() == FAKE_EDID_128

    def test_writes_existing_override_file(self, tmp_path):
        _target(tmp_path, "card0-HDMI-A-1", flat=True)
        write_edid_to_drm(
            "card0-HDMI-A-1",
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(tmp_path),
            debug_base=str(tmp_path / "debug"),
        )
        override_path = tmp_path / "debug" / "0" / "HDMI-A-1" / "edid_override"
        assert override_path.exists()
        assert override_path.read_bytes() == FAKE_EDID_128


class TestReadAllEdids:
    def test_read_all_edids_multiple_connectors(self, tmp_path):
        """Create multiple connector dirs with EDID files, verify all returned."""
        for name in ["card0-HDMI-A-1", "card0-DP-1", "card1-DP-2"]:
            d = tmp_path / name
            d.mkdir()
            (d / "edid").write_bytes(FAKE_EDID_128)
            (d / "status").write_bytes(b"connected\n")

        result = read_all_edids(drm_base=str(tmp_path))
        assert len(result) == 3
        assert set(result.keys()) == {"card0-HDMI-A-1", "card0-DP-1", "card1-DP-2"}
        for data in result.values():
            assert data == FAKE_EDID_128

    def test_read_all_edids_skips_no_edid(self, tmp_path):
        """Connectors without an edid file are skipped."""
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "card0-HDMI-A-1" / "edid").write_bytes(FAKE_EDID_128)
        (tmp_path / "card0-HDMI-A-1" / "status").write_bytes(b"connected\n")
        # card0-DP-1 has no edid file
        (tmp_path / "card0-DP-1").mkdir()

        result = read_all_edids(drm_base=str(tmp_path))
        assert list(result.keys()) == ["card0-HDMI-A-1"]

    def test_read_all_edids_empty(self, tmp_path):
        """No connectors returns empty dict."""
        result = read_all_edids(drm_base=str(tmp_path))
        assert result == {}


class TestWriteEdidToConnectors:
    def test_write_edid_to_connectors_success(self, tmp_path):
        """Write to multiple connectors, verify all None results."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        connectors = ["card0-HDMI-A-1", "card0-DP-1"]

        for name in connectors:
            _target(tmp_path, name)

        results = write_edid_to_connectors(
            connectors,
            FAKE_EDID_256,
            confirm=True,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )

        assert results == {"card0-HDMI-A-1": None, "card0-DP-1": None}
        # Verify files written
        assert (debug_base / "0" / "HDMI-A-1" / "edid_override").read_bytes() == FAKE_EDID_256
        assert (debug_base / "0" / "DP-1" / "edid_override").read_bytes() == FAKE_EDID_256

    def test_write_edid_to_connectors_partial_failure(self, tmp_path):
        """One invalid connector aborts the whole batch before any writes."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"

        # Set up one valid connector
        _target(tmp_path, "card0-HDMI-A-1")

        # Use an invalid connector name to trigger a failure
        results = write_edid_to_connectors(
            ["card0-HDMI-A-1", "../bad-name"],
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )

        assert all("Invalid connector name" in error for error in results.values())
        assert (debug_base / "0" / "HDMI-A-1" / "edid_override").read_bytes() == b""

    def test_write_edid_to_connectors_requires_confirm(self, tmp_path):
        """ValueError raised without confirm=True."""
        with pytest.raises(ValueError, match="confirm=True"):
            write_edid_to_connectors(
                ["card0-HDMI-A-1"],
                FAKE_EDID_128,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )


class TestConnectorRegexCoverage:
    """Verify _CONNECTOR_RE matches all known DRM connector types.

    Resolves Known Issue AC-6 (Session 3): connector regex coverage.
    """

    @pytest.mark.parametrize(
        "name",
        [
            "card0-HDMI-A-1",
            "card0-HDMI-A-2",
            "card0-HDMI-B-1",
            "card1-DP-1",
            "card0-DP-10",
            "card0-VGA-1",
            "card0-DVI-D-1",
            "card0-DVI-I-1",
            "card0-eDP-1",
            "card0-LVDS-1",
            "card0-DSI-1",
            "card0-TV-1",
            "card0-Virtual-1",
            "card0-Writeback-1",
            "card0-SPI-1",
            "card0-USB-1",
            "card0-DPI-1",
            "card0-Unknown-1",
            "card10-HDMI-A-1",
        ],
    )
    def test_known_connector_types_match(self, name, tmp_path):
        (tmp_path / name).mkdir()
        result = list_drm_connectors(drm_base=str(tmp_path))
        assert result == [name]

    @pytest.mark.parametrize(
        "name",
        [
            "renderD128",
            "card0",
            "version",
            "card0-../../etc-1",
            "../card0-HDMI-A-1",
        ],
    )
    def test_non_connectors_rejected(self, name, tmp_path):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
        result = list_drm_connectors(drm_base=str(tmp_path))
        assert result == []


class TestReadEdidTOCTOU:
    """T4.C: read_edid_from_drm uses try/except instead of exists+read."""

    def test_no_exists_probe_on_edid_file_before_read(self, tmp_path, monkeypatch):
        """The implementation must read_bytes() and catch FileNotFoundError,
        not call Path.exists() on the edid file first (race window)."""
        from pathlib import Path as _Path

        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(_make_valid_edid(1))
        (conn_dir / "status").write_bytes(b"connected\n")

        exists_calls: list[_Path] = []
        real_exists = _Path.exists

        def spy_exists(self):
            exists_calls.append(_Path(self))
            return real_exists(self)

        monkeypatch.setattr(_Path, "exists", spy_exists)
        read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))

        # The edid file itself must not be probed via Path.exists().
        edid_file = conn_dir / "edid"
        assert edid_file not in exists_calls

    def test_missing_dir_raises_connector_not_found(self, tmp_path):
        """When neither dir nor file exists, FileNotFoundError mentions connector."""
        with pytest.raises(FileNotFoundError, match="Connector directory not found"):
            read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))

    def test_missing_file_only_raises_edid_not_found(self, tmp_path):
        """Dir present but no edid file -> distinct error message."""
        (tmp_path / "card0-HDMI-A-1").mkdir()
        with pytest.raises(FileNotFoundError, match="EDID file not found"):
            read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))


class TestRequireRootGate:
    """T4.D — require_root() raises PermissionError when euid != 0."""

    def test_require_root_raises_when_non_root(self, monkeypatch):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="requires root"):
            require_root("my_op")

    def test_require_root_passes_when_root(self, monkeypatch):
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        require_root("my_op")  # no exception

    def test_require_root_message_mentions_sudo(self, monkeypatch):
        monkeypatch.setattr(os, "geteuid", lambda: 4242)
        with pytest.raises(PermissionError, match="Re-run with sudo"):
            require_root("install_X")

    def test_write_edid_to_drm_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="write_edid_to_drm"):
            write_edid_to_drm(
                "card0-HDMI-A-1",
                FAKE_EDID_128,
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )

    def test_write_edid_to_connectors_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="write_edid_to_connectors"):
            write_edid_to_connectors(
                ["card0-HDMI-A-1"],
                FAKE_EDID_128,
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )


# ---------------------------------------------------------------------------
# M4.A — Byte-level mutation-kill suites
# ---------------------------------------------------------------------------


class TestWriteEdidToConnectorsByteLevel:
    """M4.A: pin batch-write iteration order, partial-failure shape, and
    backup-abort semantics for write_edid_to_connectors."""

    def test_iteration_preserves_input_order(self, tmp_path):
        """Result dict keys must appear in the order of the connectors list."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        # Intentionally non-alphabetical input order
        connectors = ["card1-DP-2", "card0-HDMI-A-1", "card0-DP-1"]
        for name in connectors:
            _target(tmp_path, name)

        results = write_edid_to_connectors(
            connectors,
            FAKE_EDID_256,
            confirm=True,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        # Dict insertion order preserved (Python 3.7+)
        assert list(results.keys()) == connectors

    def test_per_connector_success_value_is_none(self, tmp_path):
        """Success entries must be exactly None (not False, not '')."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        _target(tmp_path, "card0-HDMI-A-1")

        results = write_edid_to_connectors(
            ["card0-HDMI-A-1"],
            FAKE_EDID_256,
            confirm=True,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        assert results["card0-HDMI-A-1"] is None

    def test_failure_value_is_error_string(self, tmp_path):
        """Failure entries must be str, not bool/None."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        results = write_edid_to_connectors(
            ["../bad"],
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        assert isinstance(results["../bad"], str)
        assert len(results["../bad"]) > 0

    def test_invalid_connector_prevents_any_batch_write(self, tmp_path):
        """Omitting backup_dir still requires complete preflight."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        # Set up two valid connectors
        for n in ["card0-HDMI-A-1", "card0-DP-1"]:
            _target(tmp_path, n)
        # Insert a bad one in the middle
        results = write_edid_to_connectors(
            ["card0-HDMI-A-1", "../bad", "card0-DP-1"],
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        assert all("Invalid connector name" in value for value in results.values())
        assert all(node.read_bytes() == b"" for node in debug_base.rglob("edid_override"))

    def test_backup_failure_aborts_all_with_uniform_message(self, tmp_path):
        """Backup phase failure -> every connector key gets 'Aborted: ...'."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        backup_dir = tmp_path / "backups"
        for key in ("card0-HDMI-A-1", "card0-DP-1", "card0-HDMI-A-2"):
            _target(tmp_path, key)
        (drm_base / "card0-DP-1" / "edid").unlink()

        connectors = ["card0-HDMI-A-1", "card0-DP-1", "card0-HDMI-A-2"]
        results = write_edid_to_connectors(
            connectors,
            FAKE_EDID_128,
            confirm=True,
            backup_dir=str(backup_dir),
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        # Every connector must have an Aborted message (not None)
        assert len(results) == len(connectors)
        for c in connectors:
            assert isinstance(results[c], str)
            assert results[c].startswith("Aborted: ")
            assert "card0-DP-1" in results[c]
        assert all(node.read_bytes() == b"" for node in debug_base.rglob("edid_override"))

    def test_backup_success_path_writes_real_data(self, tmp_path):
        """When backups succeed, debugfs override files contain new data."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        backup_dir = tmp_path / "backups"
        for n in ["card0-HDMI-A-1", "card0-DP-1"]:
            _target(tmp_path, n)

        results = write_edid_to_connectors(
            ["card0-HDMI-A-1", "card0-DP-1"],
            FAKE_EDID_256,
            confirm=True,
            backup_dir=str(backup_dir),
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        assert results == {"card0-HDMI-A-1": None, "card0-DP-1": None}
        # Backup files written for both
        backup_files = sorted(p.name for p in backup_dir.iterdir())
        assert any(n.startswith("card0-HDMI-A-1_") for n in backup_files)
        assert any(n.startswith("card0-DP-1_") for n in backup_files)
        # Wrote FAKE_EDID_256 (256 bytes, not 128) to debugfs
        for suffix in ("HDMI-A-1", "DP-1"):
            overr = debug_base / "0" / suffix / "edid_override"
            assert overr.read_bytes() == FAKE_EDID_256
            assert len(overr.read_bytes()) == 256

    def test_uses_default_when_backup_dir_none(self, tmp_path):
        """A verified backup is mandatory even with default arguments."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"
        _target(tmp_path, "card0-HDMI-A-1")

        results = write_edid_to_connectors(
            ["card0-HDMI-A-1"],
            FAKE_EDID_128,
            confirm=True,
            backup_dir=None,
            drm_base=str(drm_base),
            debug_base=str(debug_base),
        )
        assert results == {"card0-HDMI-A-1": None}
        [backup] = (tmp_path / "direct-backups").glob("*.bin")
        assert system.load_override_snapshot(backup).original == FAKE_EDID_128

    def test_empty_connector_list_returns_empty_dict(self, tmp_path):
        """Zero connectors -> zero results, no error."""
        results = write_edid_to_connectors(
            [],
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(tmp_path),
            debug_base=str(tmp_path / "debug"),
        )
        assert results == {}

    def test_confirm_false_raises_exact_message(self, tmp_path):
        with pytest.raises(ValueError, match="Write Safety: confirm=True"):
            write_edid_to_connectors(
                ["card0-HDMI-A-1"],
                FAKE_EDID_128,
                confirm=False,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )


class TestWriteEdidToDrmByteLevel:
    """M4.A: pin debugfs path construction + validate_complete_edid ordering."""

    def test_override_path_uses_card_num_then_suffix(self, tmp_path):
        """Override path = {debug_base}/{card_num}/{suffix}/edid_override."""
        debug_base = tmp_path / "debug"
        _target(tmp_path, "card1-DP-2", flat=True)
        write_edid_to_drm(
            "card1-DP-2",
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(tmp_path),
            debug_base=str(debug_base),
        )
        override = debug_base / "1" / "DP-2" / "edid_override"
        assert override.exists()
        assert override.read_bytes() == FAKE_EDID_128
        # Wrong combinations must not have been created
        assert not (debug_base / "0" / "DP-2" / "edid_override").exists()
        assert not (debug_base / "1" / "HDMI-A-1" / "edid_override").exists()

    def test_override_path_card10(self, tmp_path):
        """card10 means card_num='10', not '1' or '0'."""
        debug_base = tmp_path / "debug"
        _target(tmp_path, "card10-HDMI-A-1", flat=True)
        write_edid_to_drm(
            "card10-HDMI-A-1",
            FAKE_EDID_128,
            confirm=True,
            drm_base=str(tmp_path),
            debug_base=str(debug_base),
        )
        assert (debug_base / "10" / "HDMI-A-1" / "edid_override").exists()
        assert not (debug_base / "1" / "HDMI-A-1" / "edid_override").exists()
        assert not (debug_base / "0" / "HDMI-A-1" / "edid_override").exists()

    def test_validate_complete_edid_runs_before_root_check(
        self,
        tmp_path,
        monkeypatch,
    ):
        """Bad EDID structure raises ValueError even for non-root callers.
        This pins the ordering: data validation -> root check."""
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        # Bad header (no 00FFFFFFFFFFFF00 magic)
        bad = bytearray(128)
        bad[127] = (-sum(bad[:127])) & 0xFF
        with pytest.raises(ValueError):
            write_edid_to_drm(
                "card0-HDMI-A-1",
                bytes(bad),
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(tmp_path / "debug"),
            )

    def test_validate_runs_before_write(self, tmp_path):
        """Bad EDID checksum prevents any file from being written."""
        debug_base = tmp_path / "debug"
        bad = bytearray(FAKE_EDID_128)
        bad[127] = (bad[127] + 1) & 0xFF  # break checksum
        with pytest.raises(ValueError):
            write_edid_to_drm(
                "card0-HDMI-A-1",
                bytes(bad),
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(debug_base),
            )
        # No override file written
        assert not (debug_base / "0" / "HDMI-A-1" / "edid_override").exists()

    def test_256_byte_edid_writes_all_bytes(self, tmp_path):
        """Multi-block EDID is written verbatim, full length."""
        debug_base = tmp_path / "debug"
        _target(tmp_path, "card0-HDMI-A-1", flat=True)
        write_edid_to_drm(
            "card0-HDMI-A-1",
            FAKE_EDID_256,
            confirm=True,
            drm_base=str(tmp_path),
            debug_base=str(debug_base),
        )
        out = (debug_base / "0" / "HDMI-A-1" / "edid_override").read_bytes()
        assert out == FAKE_EDID_256
        assert len(out) == 256

    def test_missing_debugfs_parents_are_never_created(self, tmp_path):
        debug_base = tmp_path / "deeply" / "nested" / "debug"
        with pytest.raises(FileNotFoundError):
            write_edid_to_drm(
                "card0-HDMI-A-1",
                FAKE_EDID_128,
                confirm=True,
                drm_base=str(tmp_path),
                debug_base=str(debug_base),
            )
        assert not (tmp_path / "deeply").exists()


class TestReadEdidFromDrmByteLevel:
    """M4.A: pin read_edid_from_drm length-validation + return identity."""

    def test_returns_exact_bytes(self, tmp_path):
        """Output equals input byte-for-byte, no modification."""
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        # Write a payload that's a valid multiple of 128
        payload = bytes(range(128))
        (conn_dir / "edid").write_bytes(payload)
        (conn_dir / "status").write_bytes(b"connected\n")
        out = read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))
        assert out == payload
        assert len(out) == 128

    def test_modulo_128_check_excludes_127(self, tmp_path):
        """127 bytes -> rejected (not multiple of 128)."""
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(b"\x00" * 127)
        with pytest.raises(ValueError, match="not a multiple"):
            read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))

    def test_modulo_128_check_accepts_256(self, tmp_path):
        """256 bytes (2 * 128) -> accepted."""
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        payload = b"\x00" * 256
        (conn_dir / "edid").write_bytes(payload)
        (conn_dir / "status").write_bytes(b"connected\n")
        out = read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))
        assert out == payload


# ===================================================================
# KILL5.F: post-S20 system.py survivor
# ===================================================================


class TestOptionalBackupDirectory:
    """The directory is optional. Each write still creates a backup."""

    def test_import_surface_intact(self):
        import inspect

        from edid_wizard import system as _sys

        sig = inspect.signature(_sys.write_edid_to_drm)
        # backup_dir parameter exists and defaults to None.
        assert "backup_dir" in sig.parameters
        assert sig.parameters["backup_dir"].default is None


class TestE1LinkStatusAndForceContracts:
    def test_read_connector_link_status_sysfs_and_host_fallback(self, tmp_path, monkeypatch):
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "link-status").write_text("Bad\n", encoding="ascii")
        assert system.read_connector_link_status("card0-HDMI-A-1", drm_base=str(tmp_path)) == "Bad"
        (conn_dir / "link_status").write_text("Good\n", encoding="ascii")
        assert system.read_connector_link_status("card0-HDMI-A-1", drm_base=str(tmp_path)) == "Good"
        monkeypatch.setattr(system.os, "open", lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("no dri")))
        assert system.read_connector_link_status("card99-HDMI-A-1", drm_base="/sys/class/drm") is None

    def test_check_force_reports_observed_value_and_video_hint(self, tmp_path):
        node = _target(tmp_path, "card0-HDMI-A-1")
        node.with_name("force").write_bytes(b"on\n")
        endpoint = system._Endpoint("card0-HDMI-A-1", str(tmp_path / "drm"), node, -1, (0, 0))
        with pytest.raises(ValueError, match=r"observed force='on'.*video="):
            endpoint.check_force()


class TestStage2ReprobeTimeoutSshAndLockdown:
    def test_reprobe_timeout_default_and_env_override(self, monkeypatch):
        monkeypatch.delenv(system._REPROBE_TIMEOUT_ENV, raising=False)
        assert system._REPROBE_TIMEOUT >= 3.0
        assert system._reprobe_timeout() == system._REPROBE_TIMEOUT
        monkeypatch.setenv(system._REPROBE_TIMEOUT_ENV, "5.5")
        assert system._reprobe_timeout() == 5.5
        monkeypatch.setenv(system._REPROBE_TIMEOUT_ENV, "999")
        assert system._reprobe_timeout() == system._MAX_REPROBE_TIMEOUT
        monkeypatch.setenv(system._REPROBE_TIMEOUT_ENV, "-1")
        assert system._reprobe_timeout() == system._REPROBE_TIMEOUT
        monkeypatch.setenv(system._REPROBE_TIMEOUT_ENV, "bad")
        assert system._reprobe_timeout() == system._REPROBE_TIMEOUT

    def test_ssh_ancestor_detection_and_sudo_hint(self, tmp_path, monkeypatch):
        if os.name != "posix":
            monkeypatch.setattr(system.os, "name", "posix")
        proc_root = tmp_path / "proc"
        for pid, comm, ppid in (
            (300, "python (work)", 200),
            (200, "sudo", 100),
            (100, "sshd-session", 1),
        ):
            pdir = proc_root / str(pid)
            pdir.mkdir(parents=True)
            (pdir / "comm").write_text(f"{comm}\n", encoding="ascii")
            (pdir / "stat").write_text(f"{pid} ({comm}) S {ppid} 1 1 0\n", encoding="ascii")
        # Spoofed non-root sshd-session without a verified root-owned executable is rejected.
        assert system._has_ssh_ancestor(start_pid=300, proc_root=str(proc_root)) is False
        with monkeypatch.context() as verified:
            verified.setattr(system, "_is_verified_sshd_process", lambda p: p == proc_root / "100")
            assert system._has_ssh_ancestor(start_pid=300, proc_root=str(proc_root)) is True

        # Non-SSH tree returns False cleanly.
        (proc_root / "100" / "comm").write_text("systemd\n", encoding="ascii")
        assert system._has_ssh_ancestor(start_pid=300, proc_root=str(proc_root)) is False

        # Cycle guard prevents infinite loops.
        (proc_root / "200" / "stat").write_text("200 (sudo) S 300 1 1 0\n", encoding="ascii")
        assert system._has_ssh_ancestor(start_pid=300, proc_root=str(proc_root)) is False

        # Explicit environ={} skips ancestor walk; SUDO_UID triggers ancestor check and sudo hint.
        monkeypatch.setattr(system, "_has_ssh_ancestor", lambda: True)
        assert system.is_ssh_session(environ={}) is False
        assert system.is_ssh_session(environ={"SUDO_UID": "1000"}) is True

        drm = tmp_path / "drm"
        conn = drm / "card0-HDMI-A-1"
        conn.mkdir(parents=True)
        (conn / "status").write_bytes(b"connected\n")
        monkeypatch.setattr(system, "_has_ssh_ancestor", lambda: False)
        monkeypatch.setattr(system.os, "ttyname", lambda fd: "/dev/pts/0", raising=False)
        with pytest.raises(ValueError, match=r"sudo --preserve-env=SSH_CONNECTION"):
            system.check_unsupervised_single_display(
                "card0-HDMI-A-1",
                drm_base=str(drm),
                environ={"SUDO_UID": "1000"},
            )

    def test_lockdown_messages_are_plain_english(self):
        from edid_wizard import _lockdown
        from edid_wizard._errors import LockdownActiveError

        with pytest.raises(LockdownActiveError, match="Cannot verify") as unk:
            _lockdown.require_debugfs_unlocked("unknown", "systemd")
        assert "kernel_lockdown" not in str(unk.value)
        assert "--method=firmware" not in str(unk.value)
        assert "/sys/kernel/security/lockdown" not in str(unk.value)

        with pytest.raises(LockdownActiveError, match="kernel lockdown is active") as act:
            _lockdown.require_debugfs_unlocked("integrity", "udev")
        assert "kernel_lockdown" not in str(act.value)
        assert "--method=firmware" not in str(act.value)
