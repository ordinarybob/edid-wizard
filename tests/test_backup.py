"""Tests for edid_wizard.backup — create, list, restore EDID backups."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard.backup import create_backup, list_backups, restore_backup


def _make_valid_edid(n_blocks: int = 1) -> bytes:
    """Build a structurally valid EDID payload of n_blocks * 128 bytes.

    Satisfies validate_complete_edid: correct header magic, correct
    extension count at byte 126, and per-block checksums summing to 0.
    """
    assert n_blocks >= 1
    base = bytearray(128)
    base[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    base[126] = n_blocks - 1
    base[127] = (-sum(base[:127])) & 0xFF
    payload = bytes(base)
    for _ in range(n_blocks - 1):
        ext = bytearray(128)
        ext[:3] = bytes((2, 3, 4))  # Empty CTA collection with no timings.
        ext[127] = (-sum(ext[:127])) & 0xFF
        payload += bytes(ext)
    return payload


@pytest.fixture
def minimal_edid() -> bytes:
    """A minimal 128-byte structurally valid EDID block."""
    return _make_valid_edid(1)


@pytest.fixture
def two_block_edid() -> bytes:
    """A 256-byte structurally valid EDID (two blocks)."""
    return _make_valid_edid(2)


def test_placeholder_extension_is_never_a_recovery_source(tmp_path: Path, two_block_edid: bytes) -> None:
    incomplete = two_block_edid[:128] + bytes(128)
    with pytest.raises(ValueError, match="Unresolved default extension"):
        create_backup(incomplete, "DP-1", str(tmp_path))
    assert not list(tmp_path.iterdir())
    path = tmp_path / "incomplete.bin"
    path.write_bytes(incomplete)
    with pytest.raises(ValueError, match="Unresolved default extension"):
        restore_backup(path)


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
        # Remaining part should be YYYYMMDD_HHMMSS_ffffff
        date_time_part = stem[len("HDMI-A-1_") :]
        parts = date_time_part.split("_")
        assert len(parts) == 3
        assert len(parts[0]) == 8  # YYYYMMDD
        assert len(parts[1]) == 6  # HHMMSS
        assert len(parts[2]) == 6  # microseconds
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
        create_backup(minimal_edid, "AAA-1", backup_dir=str(tmp_path))
        create_backup(minimal_edid, "ZZZ-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 2
        # sorted by glob (alphabetical), AAA comes before ZZZ
        assert results[0][0] == "AAA-1"
        assert results[1][0] == "ZZZ-1"

    def test_multiple_backups_same_connector(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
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

    def test_raises_for_invalid_edid_content(self, tmp_path: Path) -> None:
        # Size is a valid multiple of 128, but content fails EDID validation
        # (no header magic, bad checksum). Symmetric to create_backup's
        # validate_complete_edid guard (P1.5d).
        bad_file = tmp_path / "zeros.bin"
        bad_file.write_bytes(bytes(128))
        with pytest.raises(ValueError):
            restore_backup(str(bad_file))

    def test_accepts_valid_edid_content(self, tmp_path: Path, minimal_edid: bytes) -> None:
        # Bypass create_backup to write directly, ensuring restore_backup
        # itself accepts a structurally valid EDID.
        good_file = tmp_path / "good.bin"
        good_file.write_bytes(minimal_edid)
        assert restore_backup(str(good_file)) == minimal_edid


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
        data_a = _make_valid_edid(1)
        data_b = _make_valid_edid(2)
        create_backup(data_a, "DP-1", backup_dir=str(tmp_path))
        create_backup(data_b, "DP-2", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 2
        restored_map = {name: restore_backup(str(path)) for name, path in results}
        assert restored_map["DP-1"] == data_a
        assert restored_map["DP-2"] == data_b


# ─────────────────────────────────────────────────────────────────────────────
# M4.B: list_backups + restore_backup byte/sort-level pins (5 survivors total)
# ─────────────────────────────────────────────────────────────────────────────


class TestListBackupsExact:
    """Pin list_backups behaviour for backup.py (4 survivors in list_backups)."""

    def test_returns_list_type(self, tmp_path: Path) -> None:
        # Pin: return type is list (not tuple, not generator)
        result = list_backups(backup_dir=str(tmp_path))
        assert isinstance(result, list)

    def test_each_entry_is_tuple_of_str_and_path(self, tmp_path: Path, minimal_edid: bytes) -> None:
        create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        name, path = results[0]
        # Pin: first element is str, second is Path
        assert isinstance(name, str)
        assert isinstance(path, Path)

    def test_sort_is_lexicographic_filename_order(self, tmp_path: Path) -> None:
        # Write three .bin files directly with deterministic names so we
        # can pin the sort order without relying on timestamp tie-breaks.
        (tmp_path / "ZZZ_20260101_120000.bin").write_bytes(b"\x00" * 128)
        (tmp_path / "AAA_20260101_120000.bin").write_bytes(b"\x00" * 128)
        (tmp_path / "MMM_20260101_120000.bin").write_bytes(b"\x00" * 128)
        results = list_backups(backup_dir=str(tmp_path))
        names = [name for name, _ in results]
        # Pin: results are in lexicographic order of the underlying file path
        assert names == ["AAA", "MMM", "ZZZ"]

    def test_connector_name_strips_only_last_two_underscore_parts(self, tmp_path: Path) -> None:
        # connector with underscores: "DP_MST-1" → keep "DP_MST-1"
        (tmp_path / "DP_MST-1_20260101_120000.bin").write_bytes(b"\x00" * 128)
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        name, _ = results[0]
        # Pin: rsplit("_", 2) keeps connector intact even with internal underscores
        assert name == "DP_MST-1"

    def test_short_stem_without_timestamp_returns_full_stem(self, tmp_path: Path) -> None:
        # Pin: when stem has < 3 underscore-parts, full stem is returned as name
        (tmp_path / "weird.bin").write_bytes(b"\x00" * 128)
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        name, _ = results[0]
        assert name == "weird"

    def test_two_underscore_stem_returns_full_stem(self, tmp_path: Path) -> None:
        # Pin: "a_b" has only 2 parts → len(parts)==2, < 3, returns full stem
        (tmp_path / "a_b.bin").write_bytes(b"\x00" * 128)
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        name, _ = results[0]
        assert name == "a_b"

    def test_path_returned_points_to_actual_file(self, tmp_path: Path, minimal_edid: bytes) -> None:
        backup_path = create_backup(minimal_edid, "HDMI-A-1", backup_dir=str(tmp_path))
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        _, path = results[0]
        # Pin: returned path equals create_backup's returned path
        assert path == backup_path
        assert path.read_bytes() == minimal_edid

    def test_only_bin_extension_files_included(self, tmp_path: Path) -> None:
        # Pin: glob pattern is "*.bin" exactly; .bak, .txt, no-ext all excluded
        (tmp_path / "real_20260101_120000.bin").write_bytes(b"\x00" * 128)
        (tmp_path / "fake_20260101_120000.bak").write_bytes(b"\x00" * 128)
        (tmp_path / "fake_20260101_120000.txt").write_bytes(b"\x00" * 128)
        (tmp_path / "noextension").write_bytes(b"\x00" * 128)
        results = list_backups(backup_dir=str(tmp_path))
        assert len(results) == 1
        assert results[0][0] == "real"


class TestRestoreBackupExact:
    """Pin restore_backup behaviour (1 survivor in restore_backup)."""

    def test_returns_bytes_type(self, tmp_path: Path, minimal_edid: bytes) -> None:
        backup_path = create_backup(minimal_edid, "DP-1", backup_dir=str(tmp_path))
        result = restore_backup(str(backup_path))
        # Pin: return type is bytes (not bytearray, not memoryview)
        assert type(result) is bytes

    def test_returns_full_content_byte_for_byte(self, tmp_path: Path, two_block_edid: bytes) -> None:
        backup_path = create_backup(two_block_edid, "DP-1", backup_dir=str(tmp_path))
        result = restore_backup(str(backup_path))
        # Pin: every byte matches, length matches exactly
        assert len(result) == len(two_block_edid)
        for i in range(len(result)):
            assert result[i] == two_block_edid[i], f"byte {i} differs"

    def test_size_128_multiple_check_uses_mod_not_div(self, tmp_path: Path) -> None:
        # Pin: size check is `len % 128 != 0`; 129 must fail
        bad = tmp_path / "off_by_one.bin"
        bad.write_bytes(b"\x00" * 129)
        with pytest.raises(ValueError, match="not a multiple of 128"):
            restore_backup(str(bad))


def test_colliding_backup_timestamps_do_not_replace_prior_data(tmp_path, minimal_edid, two_block_edid):
    with patch("edid_wizard.backup.datetime") as clock:
        clock.now.return_value = datetime(2026, 2, 3, 12, 10, 8, 3)
        first = create_backup(minimal_edid, "DP_MST-1", str(tmp_path))
        second = create_backup(two_block_edid, "DP_MST-1", str(tmp_path))
    assert first != second
    assert restore_backup(first) == minimal_edid
    assert restore_backup(second) == two_block_edid
    assert list_backups(str(tmp_path)) == [("DP_MST-1", first), ("DP_MST-1", second)]


def test_legacy_names_and_non_file_entries(tmp_path):
    old = tmp_path / "DP_MST-1_20260102_132400.bin"
    direct = tmp_path / "card0-DP-1_20260102_132400_000001.bin"
    old.touch()
    direct.touch()
    (tmp_path / "directory.bin").mkdir()
    assert list_backups(str(tmp_path)) == [("DP_MST-1", old), ("card0-DP-1", direct)]


@pytest.mark.parametrize("label", ["", ".", "..", "../outside", "/tmp/unsafe", "C:\\file", "line\nbreak"])
def test_backup_labels_are_stems_only(tmp_path, minimal_edid, label):
    with pytest.raises(ValueError, match="backup name"):
        create_backup(minimal_edid, label, str(tmp_path / "backups"))
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX link permissions")
def test_symlinked_backups_cannot_redirect_writes_or_restores(tmp_path, minimal_edid):
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        create_backup(minimal_edid, "DP-1", str(alias / "subdir"))
    assert not list(real.iterdir())
    actual = create_backup(minimal_edid, "DP-1", str(real))
    assert actual.stat().st_mode & 0o777 == 0o600
    link = tmp_path / "link.bin"
    link.symlink_to(actual)
    assert not list_backups(str(tmp_path))
    with pytest.raises(ValueError, match="regular"):
        restore_backup(link)
