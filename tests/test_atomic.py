"""Publication and failure semantics shared by export, install and recovery."""

import errno
import os
import stat
from unittest.mock import patch

import pytest

from edid_wizard._atomic import atomic_write


def test_publish_once_and_replace(tmp_path):
    dest = tmp_path / "profile.bin"
    atomic_write(dest, b"original", exclusive=True, mode=0o640)
    with pytest.raises(FileExistsError):
        atomic_write(dest, b"wrong", exclusive=True)
    assert dest.read_bytes() == b"original"
    atomic_write(dest, b"replacement")
    assert dest.read_bytes() == b"replacement"
    if os.name == "posix":
        assert stat.S_IMODE(dest.stat().st_mode) == 0o640
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize("operation", ["fsync", "replace", "fdopen"])
def test_before_publish_failure_leaves_original(tmp_path, operation):
    dest = tmp_path / "profile.bin"
    dest.write_bytes(b"good")
    with (
        patch(f"edid_wizard._atomic.os.{operation}", side_effect=OSError(errno.EIO, "injected")),
        pytest.raises(OSError, match="injected"),
    ):
        atomic_write(dest, b"wrong")
    assert dest.read_bytes() == b"good"
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.skipif(os.name != "posix", reason="Linux file semantics")
def test_link_and_non_regular_targets_are_refused(tmp_path):
    existing = tmp_path / "unrelated"
    existing.write_bytes(b"safe")
    dest = tmp_path / "target"
    dest.symlink_to(existing)
    with pytest.raises(OSError, match="symlink"):
        atomic_write(dest, b"no")
    assert dest.is_symlink()
    assert existing.read_bytes() == b"safe"
    with pytest.raises(OSError, match="regular"):
        atomic_write(tmp_path, b"no")


def test_concurrent_change_detected_before_replace(tmp_path):
    dest = tmp_path / "target"
    dest.write_bytes(b"original")
    real_sync = os.fsync

    def competing_change(fd):
        real_sync(fd)
        dest.write_bytes(b"newer")

    with (
        patch("edid_wizard._atomic.os.fsync", side_effect=competing_change),
        pytest.raises(OSError, match="changed"),
    ):
        atomic_write(dest, b"wrong")
    assert dest.read_bytes() == b"newer"
    assert list(tmp_path.iterdir()) == [dest]
