"""Tests for edid_wizard.system — Phase 6: System integration."""

import pytest

from edid_wizard.system import (
    list_drm_connectors,
    read_all_edids,
    read_edid_from_drm,
    write_edid_to_connectors,
    write_edid_to_drm,
)

FAKE_EDID_128 = b"\x00" * 128
FAKE_EDID_256 = b"\x00" * 256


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
        result = read_edid_from_drm("card0-HDMI-A-1", drm_base=str(tmp_path))
        assert result == FAKE_EDID_128

    def test_256_bytes(self, tmp_path):
        conn_dir = tmp_path / "card0-HDMI-A-1"
        conn_dir.mkdir()
        (conn_dir / "edid").write_bytes(FAKE_EDID_256)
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
    def test_no_confirm_raises(self):
        with pytest.raises(ValueError, match="confirm=True"):
            write_edid_to_drm("card0-HDMI-A-1", FAKE_EDID_128)

    def test_validates_data_length(self, tmp_path):
        with pytest.raises(ValueError, match="not a multiple"):
            write_edid_to_drm(
                "card0-HDMI-A-1", b"\x00" * 100, confirm=True,
                drm_base=str(tmp_path), debug_base=str(tmp_path / "debug"),
            )

    def test_validates_empty_data(self, tmp_path):
        with pytest.raises(ValueError, match="not be empty"):
            write_edid_to_drm(
                "card0-HDMI-A-1", b"", confirm=True,
                drm_base=str(tmp_path), debug_base=str(tmp_path / "debug"),
            )

    def test_path_traversal_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid connector name"):
            write_edid_to_drm(
                "../etc/passwd", FAKE_EDID_128, confirm=True,
                drm_base=str(tmp_path), debug_base=str(tmp_path / "debug"),
            )

    def test_backup_created(self, tmp_path):
        drm_base = tmp_path / "drm"
        conn_dir = drm_base / "card0-HDMI-A-1"
        conn_dir.mkdir(parents=True)
        (conn_dir / "edid").write_bytes(FAKE_EDID_128)

        debug_base = tmp_path / "debug"
        backup_dir = tmp_path / "backups"

        write_edid_to_drm(
            "card0-HDMI-A-1", FAKE_EDID_256, confirm=True,
            backup_dir=str(backup_dir),
            drm_base=str(drm_base), debug_base=str(debug_base),
        )

        backup_files = list(backup_dir.iterdir())
        assert len(backup_files) == 1
        assert backup_files[0].name.startswith("card0-HDMI-A-1_")
        assert backup_files[0].read_bytes() == FAKE_EDID_128

    def test_creates_override_file(self, tmp_path):
        write_edid_to_drm(
            "card0-HDMI-A-1", FAKE_EDID_128, confirm=True,
            drm_base=str(tmp_path), debug_base=str(tmp_path / "debug"),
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

        result = read_all_edids(drm_base=str(tmp_path))
        assert len(result) == 3
        assert set(result.keys()) == {"card0-HDMI-A-1", "card0-DP-1", "card1-DP-2"}
        for data in result.values():
            assert data == FAKE_EDID_128

    def test_read_all_edids_skips_no_edid(self, tmp_path):
        """Connectors without an edid file are skipped."""
        (tmp_path / "card0-HDMI-A-1").mkdir()
        (tmp_path / "card0-HDMI-A-1" / "edid").write_bytes(FAKE_EDID_128)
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
            d = drm_base / name
            d.mkdir(parents=True)
            (d / "edid").write_bytes(FAKE_EDID_128)

        results = write_edid_to_connectors(
            connectors, FAKE_EDID_256, confirm=True,
            drm_base=str(drm_base), debug_base=str(debug_base),
        )

        assert results == {"card0-HDMI-A-1": None, "card0-DP-1": None}
        # Verify files written
        assert (debug_base / "0" / "HDMI-A-1" / "edid_override").read_bytes() == FAKE_EDID_256
        assert (debug_base / "0" / "DP-1" / "edid_override").read_bytes() == FAKE_EDID_256

    def test_write_edid_to_connectors_partial_failure(self, tmp_path):
        """One connector has invalid name, others succeed."""
        drm_base = tmp_path / "drm"
        debug_base = tmp_path / "debug"

        # Set up one valid connector
        d = drm_base / "card0-HDMI-A-1"
        d.mkdir(parents=True)
        (d / "edid").write_bytes(FAKE_EDID_128)

        # Use an invalid connector name to trigger a failure
        results = write_edid_to_connectors(
            ["card0-HDMI-A-1", "../bad-name"],
            FAKE_EDID_128, confirm=True,
            drm_base=str(drm_base), debug_base=str(debug_base),
        )

        assert results["card0-HDMI-A-1"] is None
        assert results["../bad-name"] is not None  # error message string

    def test_write_edid_to_connectors_requires_confirm(self):
        """ValueError raised without confirm=True."""
        with pytest.raises(ValueError, match="confirm=True"):
            write_edid_to_connectors(
                ["card0-HDMI-A-1"], FAKE_EDID_128,
            )

