"""Tests for edid_wizard.backup — create, list, restore EDID backups."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from edid_wizard.backup import create_backup, list_backups, restore_backup


@pytest.fixture
def minimal_edid() -> bytes:
    """A minimal 128-byte EDID block (all zeros)."""
    return bytes(128)


@pytest.fixture
def two_block_edid() -> bytes:
    """A 256-byte EDID (two blocks)."""
    return bytes(256)


class TestCreateBackup:
    def test_creates_file_with_correct_content(self, tmp_path: Path, minimal_edid: bytes) -> None:
        backup_path = create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        assert backup_path.exists()
        assert backup_path.read_bytes() == minimal_edid

    def test_creates_file_with_correct_size(self, tmp_path: Path, two_block_edid: bytes) -> None:
        backup_path = create_backup(two_block_edid, "DP-1", backup_dir=str(tmp_path))
        assert backup_path.stat().st_size == 256

    def test_filename_includes_connector_and_timestamp(self, tmp_path: Path, minimal_edid: bytes) -> None:
        backup_path = create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        stem = backup_path.stem
        assert stem.startswith("HDMI-A-1_")
        # Remaining part should be YYYYMMDD_HHMMSS
        date_time_part = stem[len("HDMI-A-1_"):]
        parts = date_time_part.split("_")
        assert len(parts) == 2
        assert len(parts[0]) == 8  # YYYYMMDD
        assert len(parts[1]) == 6  # HHMMSS
        assert backup_path.suffix == ".bin"

    def test_creates_backup_dir_if_missing(self, tmp_path: Path, minimal_edid: bytes) -> None:
        nested = tmp_path / "deep" / "nested" / "backups"
        assert not nested.exists()
        backup_path = create_backup(minimal_edid, "DP-2", backup_dir=str(nested))
        assert nested.is_dir()
        assert backup_path.exists()


class TestListBackups:
    def test_empty_for_empty_directory(self, tmp_path: Path) -> None:
        assert list_backups(backup_dir=str(tmp_path)) == []

    def test_empty_for_nonexistent_directory(self, tmp_path: Path) -> None:
        assert list_backups(backup_dir=str(tmp_path / "does-not-exist")) == []

    def test_returns_created_backups(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        connector_name, path = results[0]
        assert connector_name == "HDMI-A-1"
        assert path.exists()

    def test_sorts_by_name(self, tmp_path: Path, minimal_edid: bytes) -> None:
        # Create two backups with a small time gap so timestamps differ
        create_backup(minimal_edid, "AAA-1", backup_dir=str(tmp_path))
        time.sleep(1.1)
        create_backup(minimal_edid, "ZZZ-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 2
        # sorted by glob (alphabetical), AAA comes before ZZZ
        assert results[0][0] == "AAA-1"
        assert results[1][0] == "ZZZ-1"

    def test_multiple_backups_same_connector(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        time.sleep(1.1)
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 2
        assert all(name == "HDMI-A-1" for name, _ in results)

    def test_distinguishes_different_connectors(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        create_backup(minimal_edid, "DP-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        names = {name for name, _ in results}
        assert names == {"HDMI-A-1", "DP-1"}

    def test_ignores_non_bin_files(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        (tmp_path / "notes.txt").write_text("not a backup")
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1


class TestRestoreBackup:
    def test_returns_original_bytes(self, tmp_path: Path, minimal_edid: bytes) -> None:
        backup_path = create_backup(minimal_edid, "DP-1", backup_dir=str(tmp_path))
        restored = restore_backup(str(backup_path))
        assert restored == minimal_edid

    def test_returns_multi_block_bytes(self, tmp_path: Path, two_block_edid: bytes) -> None:
        backup_path = create_backup(two_block_edid, "DP-1", backup_dir=str(tmp_path))
        restored = restore_backup(str(backup_path))
        assert restored == two_block_edid

    def test_raises_for_invalid_size(self, tmp_path: Path) -> None:
        bad_file = tmp_path / "bad.bin"
        bad_file.write_bytes(bytes(100))
        with pytest.raises(ValueError, match="not a multiple of 128"):
            restore_backup(str(bad_file))

    def test_raises_for_empty_file(self, tmp_path: Path) -> None:
        empty_file = tmp_path / "empty.bin"
        empty_file.write_bytes(b"")
        with pytest.raises(ValueError, match="not a multiple of 128"):
            restore_backup(str(empty_file))

    def test_raises_for_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            restore_backup(str(tmp_path / "nonexistent.bin"))


class TestRoundTrip:
    def test_create_list_restore(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        connector_name, path = results[0]
        assert connector_name == "HDMI-A-1"
        restored = restore_backup(str(path))
        assert restored == minimal_edid

    def test_round_trip_with_real_fixture(self, tmp_path: Path, lg_g4_raw: bytes) -> None:
        backup_path = create_backup(lg_g4_raw, "HDMI-A-2", backup_dir=str(tmp_path))
        restored = restore_backup(str(backup_path))
        assert restored == lg_g4_raw

    def test_round_trip_preserves_content_across_multiple(self, tmp_path: Path) -> None:
        data_a = bytes(range(128))
        data_b = bytes(range(127, -1, -1))
        create_backup(data_a, "DP-1", backup_dir=str(tmp_path))
        time.sleep(1.1)
        create_backup(data_b, "DP-2", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 2
        restored_map = {name: restore_backup(str(path)) for name, path in results}
        assert restored_map["DP-1"] == data_a
        assert restored_map["DP-2"] == data_b
