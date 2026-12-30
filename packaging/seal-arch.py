#!/usr/bin/env python3
"""Pin and verify the SHA-256 checksum of the release sdist in Arch packaging files."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import sys
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

PLACEHOLDER = "REPLACE_WITH_VERIFIED_SDIST_SHA256"
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_PKGBUILD_SUM_RE = re.compile(r"^sha256sums=\('([^']*)'\)$")
_SRCINFO_SUM_RE = re.compile(r"^(\s*)sha256sums = (.*)$")
_CHUNK_SIZE = 65536


def _require_regular_file(path: Path, label: str) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ValueError(f"{label} is not accessible: {path} ({exc.strerror or exc})") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"Refusing symbolic link for {label}: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{label} is not a regular file: {path}")
    return info


def _sha256_file(path: Path) -> str:
    _require_regular_file(path, "sdist archive")
    hasher = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError(f"sdist archive is not a regular file: {path}")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            while chunk := stream.read(_CHUNK_SIZE):
                hasher.update(chunk)
    finally:
        if fd >= 0:
            os.close(fd)
    return hasher.hexdigest()


def _resolve_sdist(raw: str | None) -> Path:
    if raw is not None:
        return Path(raw)
    matches = sorted(Path("dist").glob("edid_wizard-*.tar.gz"))
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one dist/edid_wizard-*.tar.gz archive, found {len(matches)}. Pass --sdist PATH."
        )
    return matches[0]


def _read_lines_lf(path: Path, label: str) -> tuple[list[str], int]:
    info = _require_regular_file(path, label)
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} is not valid UTF-8: {path}") from exc
    return text.replace("\r\n", "\n").splitlines(), stat.S_IMODE(info.st_mode)


def _atomic_write_text(path: Path, text: str, mode: int) -> None:
    _require_regular_file(path, str(path))
    payload = text.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = Path("")
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_path.name:
            with suppress(OSError):
                tmp_path.unlink()


def _find_single_sum(lines: list[str], pattern: re.Pattern[str], label: str, group: int) -> tuple[int, str]:
    hits: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        match = pattern.fullmatch(line)
        if match is not None:
            hits.append((idx, match.group(group)))
    if len(hits) != 1:
        raise ValueError(f"Expected exactly one sha256sums entry in {label}, found {len(hits)}")
    return hits[0]


def _validate_digest(value: str, expected: str, label: str) -> None:
    cleaned = value.strip()
    if cleaned.upper() == "SKIP":
        raise ValueError(f"{label} still uses unverified 'SKIP' checksum")
    if cleaned == PLACEHOLDER:
        raise ValueError(f"{label} still uses placeholder checksum {PLACEHOLDER!r}")
    if _HEX64_RE.fullmatch(cleaned) is None:
        raise ValueError(f"{label} contains an invalid SHA-256 checksum: {cleaned!r}")
    if cleaned != expected:
        raise ValueError(f"{label} checksum mismatch: expected {expected}, found {cleaned}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seal-arch.py",
        description="Write or verify the sdist SHA-256 checksum in packaging/arch/PKGBUILD and .SRCINFO.",
    )
    parser.add_argument(
        "--sdist",
        default=None,
        metavar="PATH",
        help="Path to the release sdist tarball (default: single dist/edid_wizard-*.tar.gz)",
    )
    parser.add_argument(
        "--pkgbuild",
        default="packaging/arch/PKGBUILD",
        metavar="PATH",
        help="Path to PKGBUILD (default: packaging/arch/PKGBUILD)",
    )
    parser.add_argument(
        "--srcinfo",
        default="packaging/arch/.SRCINFO",
        metavar="PATH",
        help="Path to .SRCINFO (default: packaging/arch/.SRCINFO)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing checksums match the sdist instead of updating files",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        sdist_path = _resolve_sdist(args.sdist)
        pkgbuild_path = Path(args.pkgbuild)
        srcinfo_path = Path(args.srcinfo)

        digest = _sha256_file(sdist_path)
        pkg_lines, pkg_mode = _read_lines_lf(pkgbuild_path, "PKGBUILD")
        src_lines, src_mode = _read_lines_lf(srcinfo_path, ".SRCINFO")

        pkg_idx, pkg_val = _find_single_sum(pkg_lines, _PKGBUILD_SUM_RE, "PKGBUILD", 1)
        src_idx, src_val = _find_single_sum(src_lines, _SRCINFO_SUM_RE, ".SRCINFO", 2)

        if args.check:
            _validate_digest(pkg_val, digest, str(pkgbuild_path))
            _validate_digest(src_val, digest, str(srcinfo_path))
            print(f"OK: {pkgbuild_path} and {srcinfo_path} match {sdist_path.name} ({digest})")
            return 0

        src_match = _SRCINFO_SUM_RE.fullmatch(src_lines[src_idx])
        assert src_match is not None
        pkg_lines[pkg_idx] = f"sha256sums=('{digest}')"
        src_lines[src_idx] = f"{src_match.group(1)}sha256sums = {digest}"

        _atomic_write_text(pkgbuild_path, "\n".join(pkg_lines) + "\n", pkg_mode)
        _atomic_write_text(srcinfo_path, "\n".join(src_lines) + "\n", src_mode)
        print(f"Sealed {pkgbuild_path} and {srcinfo_path} with {sdist_path.name} ({digest})")
        return 0
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
