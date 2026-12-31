"""Initramfs registration, selection and checks against the selected images."""

from __future__ import annotations

import bz2
import gzip
import json
import lzma
import os
import re
import shlex
import stat
import subprocess
import tempfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import IO, NamedTuple, Protocol, cast, runtime_checkable

from . import _marker_block
from . import _subprocess as _subproc
from ._boot_files import Reversible
from ._bootloader_backends import BootloaderBackend, BootTarget
from ._errors import InitramfsRegenerateError, NoSupportedInitramfsError
from ._logging import get_logger

logger = get_logger(__name__)
_SUBPROCESS_TIMEOUT = 300.0
_RELEASE_RE = re.compile(r"[0-9][A-Za-z0-9._+~-]*")
_SAFE_FIRMWARE_PATH_RE = re.compile(r"^/lib/firmware/edid/[A-Za-z0-9._-]+\.bin$")
_INSPECTION_ERRORS = (
    OSError, EOFError, ValueError, zlib.error, lzma.LZMAError, subprocess.SubprocessError, NoSupportedInitramfsError,
)


def _run(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
    return _subproc.run(cmd, timeout=_SUBPROCESS_TIMEOUT)


def _check_call(cmd: list[str], context: str) -> None:
    try:
        result = _run(cmd)
    except subprocess.TimeoutExpired as exc:
        raise InitramfsRegenerateError(f"{context}: timed out after {_SUBPROCESS_TIMEOUT}s") from exc
    except OSError as exc:
        raise InitramfsRegenerateError(f"{context}: cannot run {cmd[0]}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise InitramfsRegenerateError(f"{context}: exit {result.returncode}: {stderr}")


def _assert_safe_firmware_path(path: str) -> None:
    if not isinstance(path, str):
        raise ValueError(f"firmware path must be str, got {type(path).__name__}")
    if not _SAFE_FIRMWARE_PATH_RE.fullmatch(path):
        raise ValueError(f"Unsafe firmware path for initramfs config: {path!r}")


@runtime_checkable
class InitramfsBackend(Protocol):
    """A generator bound to the image files referenced by the boot loader."""

    @classmethod
    def probe(cls) -> bool: ...

    def target_kernel_releases(self) -> tuple[str, ...]: ...

    def regenerate(self) -> None: ...

    def transaction(self, path: str) -> AbstractContextManager[None]: ...

    def verify_firmware_file(self, path: str) -> bool | None: ...

    def register_firmware_file(self, path: str) -> None: ...

    def unregister_firmware_file(self, path: str) -> None: ...

    def is_firmware_file_registered(self, path: str) -> bool: ...


def _read_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


@contextmanager
def _decompress(src: IO[bytes], magic: bytes) -> Iterator[IO[bytes]]:
    """Use standard readers or the Linux compressor, without extracting paths."""
    if magic.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=src) as gz:
            yield cast(IO[bytes], gz)
        return
    if magic.startswith(b"\xfd7zXZ\x00") or magic.startswith(b"\x5d\x00"):
        with lzma.LZMAFile(src) as xz:
            yield xz
        return
    if magic.startswith(b"BZh"):
        with bz2.BZ2File(src) as bz:
            yield bz
        return
    codecs = {
        b"\x28\xb5\x2f\xfd": "zstd",
        b"\x04\x22\x4d\x18": "lz4",
        b"\x02\x21\x4c\x18": "lz4",
        b"\x89LZO": "lzop",
    }
    tool = codecs.get(magic[:4])
    if not tool:
        raise ValueError("Unsupported initramfs compression or invalid archive")
    # Seek the underlying descriptor to the buffered stream's logical position.
    offset = src.tell()
    os.lseek(src.fileno(), offset, os.SEEK_SET)
    with tempfile.TemporaryFile() as decoded:
        result = _subproc.run(
            [tool, "-dc"],
            stdin=src,
            stdout=decoded,
            stderr=subprocess.PIPE,
            capture_output=False,
            timeout=_SUBPROCESS_TIMEOUT,
        )
        if result.returncode:
            raise ValueError(f"Failed to decompress initramfs with {tool}")
        decoded.seek(0)
        yield decoded


def _read_exact(src: IO[bytes], n: int) -> bytes:
    data = src.read(n)
    if len(data) != n:
        raise ValueError("Truncated initramfs")
    return data


def firmware_search_prefixes(release: str) -> tuple[str, ...]:
    """Linux lookup order before /lib/firmware. See driver-api/firmware/fw_search_path.html."""
    return (f"updates/{release}", "updates", release)


class _FirmwareMembers(NamedTuple):
    canonical: dict[str, bytes]
    effective: dict[str, bytes]

    def selected(self, path: str, *, canonical_first: bool) -> bytes | None:
        # An explicit firmware_class.path=/lib/firmware is searched first.
        # If that file is absent, the regular release-specific search resumes.
        if canonical_first and path in self.canonical:
            return self.canonical[path]
        return self.effective.get(path)


def _archive_path(raw: bytes) -> bytes:
    """Compare paths inside the image without resolving '..' across possible symlinks."""
    return b"/".join(part for part in raw.split(b"/") if part not in (b"", b"."))


def _merged_usr_link(name: bytes, target: bytes) -> bool:
    if name not in (b"lib", b"lib/firmware"):
        return False
    # Relative links start in the directory containing the link. Some CPIO
    # writers include a terminating NUL in the symlink body.
    prefix = b"../" if name == b"lib/firmware" and not target.startswith(b"/") else b""
    return _archive_path(target.removesuffix(b"\0")) == prefix + b"usr/" + name


def _image_members(image: Path, include: Callable[[str], bool], release: str) -> _FirmwareMembers:
    """Inspect Linux newc/crc records, including a prepended early CPIO.

    https://www.kernel.org/doc/html/latest/driver-api/early-userspace/buffer-format.html
    Only requested firmware files are retained. Avoid extracting an entire
    privileged archive to disk and never treat a parse failure as absence.
    """
    search = tuple(f"lib/firmware/{prefix}/edid".encode() for prefix in firmware_search_prefixes(release))
    search += (b"lib/firmware/edid",)
    members: dict[bytes, dict[str, bytes]] = {root + d: {} for root in (b"", b"usr/") for d in search}
    # Linux unpacks records in order. Track only the parents of relevant EDIDs
    # and the ordinary merged-/usr links, without consulting the host filesystem.
    parents: set[bytes] = set()
    for directory in members:
        while directory:
            parents.add(directory)
            directory = directory.rpartition(b"/")[0]
    created = {b""}
    alias = b""
    has_init = False

    def scan(stream: IO[bytes], *, compressed: bool) -> None:
        nonlocal alias, has_init
        while True:
            c = stream.read(1)
            while c == b"\0":
                c = stream.read(1)
            if not c:
                return
            magic = c + _read_exact(stream, 5)
            if magic not in (b"070701", b"070702"):
                if compressed:
                    raise ValueError("Invalid CPIO record")
                stream.seek(-6, os.SEEK_CUR)
                with _decompress(stream, magic) as data:
                    scan(data, compressed=True)
                return
            fields = _read_exact(stream, 104)
            mode = int(fields[8:16], 16)
            size = int(fields[48:56], 16)
            length = int(fields[88:96], 16)
            if not 1 <= length <= 4096:
                raise ValueError("Invalid CPIO filename")
            raw = _read_exact(stream, length)
            if not raw.endswith(b"\0"):
                raise ValueError("Unterminated CPIO filename")
            name = _archive_path(raw.rstrip(b"\0"))
            if b"\0" in name or b".." in name.split(b"/"):
                raise ValueError("Invalid CPIO filename")
            _read_exact(stream, -(110 + length) % 4)
            if name == b"init" and (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                has_init = True
            if alias and name.startswith(alias + b"/"):
                name = b"usr/" + name
            parent, _, leaf = name.rpartition(b"/")
            source = members.get(parent)
            path = "/lib/firmware/edid/" + leaf.decode("ascii", errors="replace") if source is not None else ""
            if name in parents:
                if parent not in created:
                    raise ValueError("Missing initramfs firmware parent directory")
                if stat.S_ISDIR(mode) and not size and name != alias:
                    created.add(name)
                elif stat.S_ISLNK(mode) and 0 < size <= 4096 and name not in created:
                    if not _merged_usr_link(name, _read_exact(stream, size)):
                        raise ValueError("Unsupported initramfs firmware directory link")
                    alias = name
                else:
                    raise ValueError("Invalid initramfs firmware directory")
            elif source is not None and _SAFE_FIRMWARE_PATH_RE.fullmatch(path) and include(path):
                if not stat.S_ISREG(mode) or not 0 < size <= 32768:
                    raise ValueError("Invalid embedded EDID")
                if parent not in created:
                    raise ValueError("Missing embedded EDID directory")
                member = _read_exact(stream, size)
                if path in source and source[path] != member:
                    raise ValueError("Conflicting copies of embedded EDID")
                if magic == b"070702" and sum(member) & 0xFFFFFFFF != int(fields[96:], 16):
                    raise ValueError("Embedded EDID CPIO checksum failed")
                source[path] = member
            else:
                remaining = size
                while remaining:
                    remaining -= len(_read_exact(stream, min(remaining, 1024 * 1024)))
            _read_exact(stream, -size % 4)

    with image.open("rb") as src:
        scan(src, compressed=False)
    if not has_init:
        raise ValueError(f"No init in image {image}")
    root = b"usr/" if alias else b""
    effective: dict[str, bytes] = {}
    for directory in search:
        for path, member in members[root + directory].items():
            effective.setdefault(path, member)
    if not alias and any(members[b"usr/" + d].keys() - effective.keys() for d in search):
        raise ValueError(f"Cannot reach embedded /usr/lib firmware through /lib in {image}")
    return _FirmwareMembers(members[root + search[-1]], effective)


def _inspect(image: Path, include: Callable[[str], bool], release: str) -> _FirmwareMembers:
    """Read fresh contents. Equal inode, size and timestamp do not prove equal bytes."""
    identity = _image_identity(image)
    result = _image_members(image, include, release)
    if _image_identity(image) != identity:
        raise ValueError(f"Image changed while checking {image}")
    return result


def _image_identity(image: Path) -> tuple[int, ...]:
    st = image.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Not a regular boot image: {image}")
    if st.st_size == 0:
        raise ValueError(f"Empty boot image: {image}")
    return st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns


def _kernel_header(path: Path) -> str | None:
    """Read the bounded version string from a Linux/x86 boot image, if present."""
    # https://docs.kernel.org/arch/x86/boot.html#the-real-mode-kernel-header
    with path.open("rb") as source:
        header = source.read(0x210)
        if header[0x202:0x206] != b"HdrS":
            return None
        if len(header) == 0x210:
            offset = int.from_bytes(header[0x20E:0x210], "little")
            limit = 0x200 * (header[0x1F1] or 4)
            if 0 < offset < limit:
                source.seek(0x200 + offset)
                version, end, _ = source.read(limit - offset).partition(b"\0")
                release = version.partition(b" ")[0].decode("ascii", errors="replace")
                if end and _RELEASE_RE.fullmatch(release):
                    return release
    raise NoSupportedInitramfsError(f"Invalid kernel version header in {path}")


def _kernel_release(spec: str) -> str:
    """Resolve a literal kernel release or mkinitcpio's x86 kernel-image argument."""
    if _RELEASE_RE.fullmatch(spec):
        return spec
    path = Path(spec)
    if path.is_absolute() and ".." not in path.parts and path.is_file():
        release = _kernel_header(path)
        if release:
            return release
    raise NoSupportedInitramfsError(f"Cannot determine the selected kernel release from {spec!r}")


def _named_release(path: Path) -> str | None:
    """Recognize conventional flat filenames and kernel-install's <release>/linux."""
    if path.name in {"linux", "vmlinuz", "vmlinux", "Image"}:
        version = path.parent.name
    elif re.fullmatch(r"(?:vmlinu[xz]|linux|kernel|Image|bzImage)-.+", path.name):
        version = path.name.partition("-")[2]
    else:
        return None
    return version if _RELEASE_RE.fullmatch(version) else None


class _BootInput(NamedTuple):
    resolved: Path
    identity: tuple[int, ...]
    release: str | None = None


def _boot_input(path: Path, *, kernel: bool) -> _BootInput:
    """Bind a read-only input, including the destination of any boot-local alias."""
    try:
        resolved = path.resolve(strict=True)
        identity = _image_identity(resolved)
        if not kernel:
            return _BootInput(resolved, identity)
        header = _kernel_header(resolved)
        if _image_identity(resolved) != identity:
            raise NoSupportedInitramfsError(f"Kernel changed while reading {path}")
    except (OSError, RuntimeError, ValueError) as exc:
        kind = "kernel" if kernel else "early initrd"
        raise NoSupportedInitramfsError(f"Cannot inspect {kind} {path}: {exc}") from exc
    releases = {release for release in (_named_release(path), _named_release(resolved), header) if release}
    if len(releases) > 1:
        raise NoSupportedInitramfsError(f"Conflicting kernel releases for {path}: {', '.join(sorted(releases))}")
    return _BootInput(resolved, identity, next(iter(releases), None))


class _Binding(NamedTuple):
    targets: tuple[BootTarget, ...]
    releases: dict[Path, str]
    inputs: dict[Path, _BootInput]

    def search_orders(self, output: Path) -> set[bool]:
        # Preset outputs without a corresponding boot entry retain the default order.
        return {target.canonical_first for target in self.targets if target.initrd == output} or {False}


class _ImageBackend(Reversible):
    _images: tuple[Path, ...] = ()
    _kernel_specs: tuple[tuple[Path, str], ...] = ()
    _loader: BootloaderBackend | None = None
    _binding: _Binding | None = None

    def _reset_binding(self) -> None:
        if self._files is not None:
            raise InitramfsRegenerateError("Cannot change boot images during a transaction")
        self._images = ()
        self._kernel_specs = ()
        self._loader = None
        self._binding = None

    def _snapshot(self, targets: tuple[BootTarget, ...]) -> _Binding:
        releases = {path: _kernel_release(spec) for path, spec in self._kernel_specs}
        inputs: dict[Path, _BootInput] = {}
        for target in targets:
            for path in (target.kernel, *target.microcode):
                if path not in inputs:
                    inputs[path] = _boot_input(path, kernel=path == target.kernel)
            actual = inputs[target.kernel].release
            expected = releases.get(target.initrd)
            if actual is not None and actual != expected:
                raise NoSupportedInitramfsError(
                    f"Kernel {target.kernel} ({actual}) does not match initrd {target.initrd} ({expected})"
                )
        # A selected mkinitcpio preset can also read a fallback kernel
        # without a boot entry. Pin that input even if its release is unchanged.
        for _, spec in self._kernel_specs:
            kernel = Path(spec)
            if kernel.is_absolute() and kernel not in inputs:
                inputs[kernel] = _boot_input(kernel, kernel=True)
        protected = {item.resolved for item in inputs.values()}
        if any(output.resolve() in protected for output in releases):
            raise NoSupportedInitramfsError("An initramfs output would overwrite a selected kernel or early initrd")
        return _Binding(targets, releases, inputs)

    def _check_selection(self) -> None:
        """Recheck associations, including kernels sharing a path across upgrades."""
        if self._loader is None:
            return
        targets = self._loader.boot_targets()
        if self._binding is None:
            raise InitramfsRegenerateError("Selected kernel or initrd changed (missing binding). Retry preflight.")
        bad_images = [
            f"{p} (symlink)" if p.is_symlink() else f"{p} (missing or not regular file)"
            for p in self._images
            if not p.is_file() or p.is_symlink()
        ]
        if bad_images:
            raise InitramfsRegenerateError(
                f"Selected kernel or initrd changed ({', '.join(bad_images)}). Check the boot entries and retry."
            )
        if targets != self._binding.targets:
            raise InitramfsRegenerateError(
                f"Selected kernel or initrd changed (boot targets {targets!r} != {self._binding.targets!r}). "
                "Check the boot entries and retry."
            )
        if self._snapshot(targets) != self._binding:
            raise InitramfsRegenerateError(
                "Selected kernel or initrd changed (image metadata or header changed). "
                "Check the boot entries and retry."
            )

    def target_image_releases(self) -> tuple[tuple[Path, str], ...]:
        """Return the checked output and release pairs, including unlisted preset images."""
        if not self._images or not self._kernel_specs:
            raise NoSupportedInitramfsError("Bind the intended initrd and kernel before checking firmware support")
        self._check_selection()
        if self._binding:
            for target in self._binding.targets:
                if not self._binding.inputs[target.kernel].release:
                    raise NoSupportedInitramfsError(f"Cannot determine kernel release from {target.kernel}")
            return tuple(self._binding.releases.items())
        return tuple((output, _kernel_release(spec)) for output, spec in self._kernel_specs)

    def target_kernel_releases(self) -> tuple[str, ...]:
        """All distinct kernels targeted by the bound builder."""
        return tuple(dict.fromkeys(release for _, release in self.target_image_releases()))

    @contextmanager
    def transaction(self, path: str) -> Iterator[None]:
        _assert_safe_firmware_path(path)
        if not self._images:
            raise InitramfsRegenerateError("Select and verify the boot image before installation")
        self._check_selection()
        with self._changes():
            yield
            self._check_selection()

    def bind_images(self, images: tuple[Path, ...]) -> bool:
        raise NotImplementedError

    def _build(self, commands: list[list[str]], *, outputs: tuple[Path, ...] = ()) -> None:
        if not self._images or not commands:
            raise InitramfsRegenerateError("Select the intended initrd before running a builder")
        self._check_selection()
        with self._changes() as files:
            for image in outputs or self._images:
                files.remember(image)
            for cmd in commands:
                _check_call(cmd, f"{cmd[0]} regenerate")
                self._check_selection()

    def verify_firmware_file(
        self, path: str, *, preserve: Callable[[str], bool] | None = None,
    ) -> bool | None:
        """True for exact bytes in all images, False for absence, None otherwise."""
        _assert_safe_firmware_path(path)
        if not self._kernel_specs:
            return None
        try:
            found = []
            # A preset can rebuild more outputs than the loader lists. Read
            # each output once for the requested EDID and all working peers.
            for output, spec in self._kernel_specs:
                release = self._binding.releases[output] if self._binding else _kernel_release(spec)
                previous = self._files.saved.get(output) if self._files else None
                old = _inspect(previous, preserve, release) if previous and preserve else _FirmwareMembers({}, {})
                actual = _inspect(output, {path, *old.effective}.__contains__, release)
                # One output may serve entries with different search orders. Preserve
                # every selected payload, even when a canonical and an updates copy coexist.
                orders = self._binding.search_orders(output) if self._binding else {False}
                managed = actual.canonical.get(path)
                for first in orders:
                    for other in old.effective:
                        prior = old.selected(other, canonical_first=first)
                        if actual.selected(other, canonical_first=first) != prior:
                            raise InitramfsRegenerateError(f"Regeneration lost or changed {other} in {output}")
                    if managed is not None and actual.selected(path, canonical_first=first) != managed:
                        raise ValueError(f"A higher-priority firmware file overrides {path} in {output}")
                found.append(managed)
            if all(member is None for member in found):
                return False
            expected = Path(path).read_bytes()
            if expected and all(member == expected for member in found):
                return True
        except _INSPECTION_ERRORS as exc:
            logger.warning("Cannot verify %s in selected images: %s", path, exc)
        return None


def default_search_releases(image: InitramfsBackend | None, releases: tuple[str, ...]) -> tuple[str, ...]:
    """Skip updates on disk only if every boot path for a release searches /lib/firmware first."""
    if not isinstance(image, _ImageBackend) or image._binding is None:
        return releases
    binding = image._binding
    canonical = set(binding.releases.values())
    for output, release in binding.releases.items():
        if False in binding.search_orders(output):
            canonical.discard(release)
    return tuple(release for release in releases if release not in canonical)


def verify_regenerated_firmware(
    image: InitramfsBackend, path: str, preserve: Callable[[str], bool],
) -> bool | None:
    """Built-in builders can also check other displays against their rollback copies."""
    if isinstance(image, _ImageBackend) and image._files is not None:
        return image.verify_firmware_file(path, preserve=preserve)
    return image.verify_firmware_file(path)


def select_image_backend(
    bootloader: BootloaderBackend,
    candidates: list[InitramfsBackend],
) -> InitramfsBackend:
    """Select by preset or target image, never executable order alone."""
    from ._ostree_backends import RpmOstreeBootBackend, RpmOstreeInitramfsBackend
    from ._uki_backends import UkiBootBackend, UkiInitramfsBackend

    if isinstance(bootloader, RpmOstreeBootBackend):
        ostree_matched = [backend for backend in candidates if isinstance(backend, RpmOstreeInitramfsBackend)]
        if len(ostree_matched) != 1:
            raise NoSupportedInitramfsError(
                "Cannot identify one rpm-ostree initramfs backend for this installation."
            )
        object.__setattr__(ostree_matched[0], "_loader", bootloader)
        return ostree_matched[0]

    if isinstance(bootloader, UkiBootBackend):
        uki_matched = [backend for backend in candidates if isinstance(backend, UkiInitramfsBackend)]
        if len(uki_matched) != 1:
            raise NoSupportedInitramfsError(
                "Cannot identify one UKI initramfs backend for this installation."
            )
        uki_matched[0]._uki_loader = bootloader
        return uki_matched[0]

    targets = bootloader.boot_targets()
    images = tuple(dict.fromkeys(target.initrd for target in targets))
    if not images:
        raise NoSupportedInitramfsError(
            "Cannot identify all existing regular initrd images for this installation: bootloader reported none."
        )
    invalid = [
        f"{p} (symlink)" if p.is_symlink() else f"{p} (missing or not a regular file)"
        for p in images
        if not p.is_file() or p.is_symlink()
    ]
    if invalid:
        raise NoSupportedInitramfsError(
            "Cannot identify all existing regular initrd images for this installation: " + ", ".join(invalid)
        )
    matched: list[tuple[InitramfsBackend, _ImageBackend]] = []
    for backend in candidates:
        if isinstance(backend, UpdateInitramfsBackend):
            if backend._bind_targets(targets):
                matched.append((backend, backend))
        elif isinstance(backend, _ImageBackend) and backend.bind_images(images):
            matched.append((backend, backend))
    if len(matched) == 2 and all(img.name.startswith("initrd.img-") for img in images):
        by_type: dict[type[object], tuple[InitramfsBackend, _ImageBackend]] = {
            type(pair[0]): pair for pair in matched
        }
        if UpdateInitramfsBackend in by_type and DracutBackend in by_type:
            matched = [by_type[UpdateInitramfsBackend]]
    if len(matched) != 1:
        names = ", ".join(type(b).__name__ for b, _ in matched) or "none"
        detail = "0 generators matched" if not matched else f"{len(matched)} generators matched ({names})"
        raise NoSupportedInitramfsError(
            f"Cannot identify one generator for {', '.join(str(p) for p in images)} ({detail})"
        )
    selected, image_backend = matched[0]
    image_backend._loader = bootloader
    image_backend._binding = image_backend._snapshot(targets)
    return selected


def require_matching_loader(loader: BootloaderBackend, image: InitramfsBackend) -> None:
    """An injected built-in builder needs the plan selected for this exact loader."""
    from ._ostree_backends import RpmOstreeBootBackend, RpmOstreeInitramfsBackend
    from ._uki_backends import UkiBootBackend, UkiInitramfsBackend

    if isinstance(loader, RpmOstreeBootBackend) or isinstance(image, RpmOstreeInitramfsBackend):
        if not (isinstance(loader, RpmOstreeBootBackend) and isinstance(image, RpmOstreeInitramfsBackend)):
            raise NoSupportedInitramfsError(
                "RpmOstreeBootBackend and RpmOstreeInitramfsBackend must be paired together"
            )
        return

    if isinstance(loader, UkiBootBackend) or isinstance(image, UkiInitramfsBackend):
        if not (
            isinstance(loader, UkiBootBackend)
            and isinstance(image, UkiInitramfsBackend)
            and image._uki_loader is loader
        ):
            raise NoSupportedInitramfsError(
                "UkiInitramfsBackend must be bound to the matching UkiBootBackend before changing firmware"
            )
        return

    if isinstance(image, _ImageBackend) and (image._loader is not loader or image._binding is None):
        raise NoSupportedInitramfsError("Select the image builder with this bootloader before changing firmware")


class _FileHookBackend(_ImageBackend):
    _executable = False

    def _hook(self, path: str) -> tuple[Path, str]:
        raise NotImplementedError

    def register_firmware_file(self, path: str) -> None:
        _assert_safe_firmware_path(path)
        hook, body = self._hook(path)
        if hook.exists() and _read_text(hook) != body:
            raise InitramfsRegenerateError(f"Refusing to overwrite an unrecognized hook {hook}")
        with self._changes() as files:
            files.write(hook, body, executable=self._executable)

    def unregister_firmware_file(self, path: str) -> None:
        _assert_safe_firmware_path(path)
        hook, body = self._hook(path)
        if hook.exists() and _read_text(hook) != body:
            raise InitramfsRegenerateError(f"Refusing to delete an unrecognized hook {hook}")
        with self._changes() as files:
            files.remove(hook)

    def is_firmware_file_registered(self, path: str) -> bool:
        _assert_safe_firmware_path(path)
        hook, body = self._hook(path)
        try:
            return (
                not hook.is_symlink()
                and _read_text(hook) == body
                and (not self._executable or os.access(hook, os.X_OK))
            )
        except (OSError, UnicodeError):
            return False


class DracutBackend(_FileHookBackend):
    def __init__(self, *, conf_d: str = "/etc/dracut.conf.d") -> None:
        self._conf_d = Path(conf_d).resolve()

    @classmethod
    def probe(cls) -> bool:
        return _subproc.find_executable("dracut") is not None

    @staticmethod
    def _version(image: Path) -> str:
        if image.name in ("initrd", "initramfs"):
            return image.parent.name
        m = re.fullmatch(r"(?:initramfs-(.+)\.img|initrd-(.+)|initrd\.img-(.+))", image.name)
        return next((g for g in m.groups() if g is not None), "") if m else ""

    def bind_images(self, images: tuple[Path, ...]) -> bool:
        self._reset_binding()
        versions = tuple(self._version(image) for image in images)
        if not versions or not all(_RELEASE_RE.fullmatch(release) for release in versions):
            return False
        self._kernel_specs = tuple(zip(images, versions, strict=True))
        self._images = images
        return True

    def regenerate(self) -> None:
        binary = _subproc.find_executable("dracut") or "dracut"
        self._build([[binary, "--force", str(i), release] for i, release in self._kernel_specs])

    def _hook(self, path: str) -> tuple[Path, str]:
        return (self._conf_d / f"edid-wizard-{Path(path).stem}.conf", f'install_items+=" {path} "\n')


class UpdateInitramfsBackend(_FileHookBackend):
    _executable = True
    _HOOK_FUNCTIONS = Path("/usr/share/initramfs-tools/hook-functions")

    def __init__(self, *, hooks_dir: str = "/etc/initramfs-tools/hooks") -> None:
        self._hooks_dir = Path(hooks_dir).resolve()

    @classmethod
    def probe(cls) -> bool:
        binary = _subproc.find_executable("update-initramfs")
        if binary is None:
            return False
        bin_path = Path(binary)
        try:
            if bin_path.is_file():
                head = bin_path.read_bytes()[:4096].decode("utf-8", errors="replace")
                if re.search(r"\bdracut\b", head) and not re.search(r"\bmkinitramfs\b", head):
                    return False
                if not cls._HOOK_FUNCTIONS.is_file():
                    return False
        except OSError:
            pass
        return True

    def _bind_targets(self, targets: tuple[BootTarget, ...]) -> bool:
        self._reset_binding()
        images = tuple(dict.fromkeys(target.initrd for target in targets))
        if not images:
            return False
        versions: list[str] = []
        for image in images:
            if image.name.startswith("initrd.img-"):
                release = image.name.removeprefix("initrd.img-")
            elif image.name == "initrd.img":
                kernels = {target.kernel for target in targets if target.initrd == image}
                if len(kernels) != 1:
                    return False
                paired_kernel = next(iter(kernels))
                try:
                    release = _kernel_header(paired_kernel) or ""
                except (OSError, NoSupportedInitramfsError):
                    return False
            else:
                return False
            if not _RELEASE_RE.fullmatch(release):
                return False
            versions.append(release)
        self._kernel_specs = tuple(zip(images, versions, strict=True))
        self._images = images
        return True

    def bind_images(self, images: tuple[Path, ...]) -> bool:
        self._reset_binding()
        versions = tuple(image.name.removeprefix("initrd.img-") for image in images)
        if not versions or not all(i.name.startswith("initrd.img-") for i in images):
            return False
        if not all(_RELEASE_RE.fullmatch(release) for release in versions):
            return False
        self._kernel_specs = tuple(zip(images, versions, strict=True))
        self._images = images
        return True

    def regenerate(self) -> None:
        binary = _subproc.find_executable("update-initramfs") or "update-initramfs"
        self._build(
            [
                [binary, "-u", "-k", release, "-b", str(i.parent)]
                for i, release in self._kernel_specs
            ]
        )

    def _hook(self, path: str) -> tuple[Path, str]:
        hook = self._hooks_dir / f"edid-wizard-{Path(path).stem}"
        return hook, (
            "#!/bin/sh\n"
            'PREREQ=""\n'
            'prereqs() { echo "$PREREQ"; }\n'
            "case $1 in prereqs) prereqs; exit 0 ;; esac\n"
            ". /usr/share/initramfs-tools/hook-functions\n"
            f"copy_file firmware {path}\n"
        )


_BEGIN = "# BEGIN edid-wizard managed firmware"
_END = "# END edid-wizard managed firmware"


def _check_markers(text: str, path: Path) -> None:
    _marker_block.assert_paired_markers(
        text,
        begin=_BEGIN,
        end=_END,
        context=str(path),
        exc_factory=InitramfsRegenerateError,
    )


def _preset_assignments(text: str) -> tuple[dict[str, list[str]], bool]:
    """Identify literal targets without executing the shell file used by mkinitcpio -p."""
    result: dict[str, list[str]] = {}
    complete = True
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z_]\w*)=(.*)", line)
        if not match:
            # An append, indexed assignment or sourced file can add another
            # output. Only reject the preset if it would actually be run.
            complete = False
            continue
        name, value = match.groups()
        value = re.split(r"[ \t]+#", value, maxsplit=1)[0].rstrip()
        array = value.startswith("(") and value.endswith(")")
        if array:
            value = value[1:-1]
        if re.search(r"[\x60;&|<>(){}\\*?\[\]]", value) or ("$" in value and not name.endswith("_kver")):
            complete = False
        try:
            parts = shlex.split(value)
        except ValueError as exc:
            raise InitramfsRegenerateError("Invalid mkinitcpio preset") from exc
        # Bash accepts multiple assignments on one line. A scalar assignment
        # to an array also leaves any elements after index zero in place.
        if not array and (value.startswith((" ", "\t")) or len(parts) > 1 or len(result.get(name, [])) > 1):
            complete = False
        result[name] = parts
    return result, complete


def _redirects_preset(options: list[str]) -> bool:
    # mkinitcpio's parseopts accepts grouped short flags and abbreviated
    # long options. --uefi is the older spelling of --uki.
    redirects = (
        "config", "generate", "generatedir", "kernel", "kernelimage", "uki", "ukiconfig", "uefi",
        "preset", "allpresets", "remove",
    )
    for word in " ".join(options).split():
        if word.startswith("--"):
            name = word[2:].partition("=")[0]
            if name and any(option.startswith(name) for option in redirects):
                return True
        elif re.match(r"-[hLnMsVv]*[cdgkPpRU]", word):
            return True
    return False


class MkinitcpioBackend(_ImageBackend):
    def __init__(
        self,
        *,
        conf_d: str = "/etc/mkinitcpio.conf.d",
        conf_path: str = "/etc/mkinitcpio.conf",
        presets_dir: str = "/etc/mkinitcpio.d",
    ) -> None:
        self._conf_d = Path(conf_d).resolve()
        self._conf_path = Path(conf_path).absolute()
        self._presets_dir = Path(presets_dir)
        self._presets: dict[Path, str] = {}
        self._outputs: tuple[Path, ...] = ()
        self._force_main = False

    @classmethod
    def probe(cls) -> bool:
        return _subproc.find_executable("mkinitcpio") is not None

    def bind_images(self, images: tuple[Path, ...]) -> bool:
        # See mkinitcpio(8) ABOUT PRESETS. Passing -c disables drop-ins.
        self._reset_binding()
        presets: dict[Path, str] = {}
        kernels: dict[Path, str] = {}
        explicit_config = False
        for preset in sorted(self._presets_dir.glob("*.preset")):
            contents = _read_text(preset)
            data, complete = _preset_assignments(contents)
            keys = data.get("PRESETS", [])
            target = {Path(v) for key in keys for v in data.get(key + "_image", [])}
            if not target.intersection(images):
                continue
            for key in keys:
                values = data.get(key + "_image", [])
                reasons: list[str] = []
                if not complete:
                    reasons.append("preset contains dynamic or unsupported shell syntax")
                if key + "_uki" in data:
                    reasons.append(f"{key}_uki is set (UKI presets are handled by UkiBootBackend)")
                if key + "_efi_image" in data:
                    reasons.append(f"{key}_efi_image is set (EFI image presets are unsupported)")
                if len(values) != 1:
                    reasons.append(f"expected one {key}_image output, found {values!r}")
                if _redirects_preset(data.get(key + "_options", [])):
                    reasons.append(f"{key}_options redirects output ({data.get(key + '_options', [])!r})")
                if reasons:
                    raise InitramfsRegenerateError(
                        f"Cannot safely target all outputs of {preset}: {'; '.join(reasons)}"
                    )
                output = Path(values[0])
                if output in kernels:
                    raise InitramfsRegenerateError(f"Duplicate mkinitcpio output {output} in {preset}")
                spec = data.get(key + "_kver", data.get("ALL_kver", []))
                kernels[output] = spec[0] if len(spec) == 1 else ""
                config = data.get(key + "_config", data.get("ALL_config"))
                if config:
                    if len(config) != 1 or Path(config[0]) != self._conf_path:
                        raise InitramfsRegenerateError(
                            f"Unsupported preset configuration in {preset}: "
                            f"{key}_config/ALL_config={config!r} (expected {self._conf_path})"
                        )
                    explicit_config = True
            if any(not p.is_absolute() or ".." in p.parts or "$" in str(p) for p in target):
                raise InitramfsRegenerateError(f"Cannot resolve mkinitcpio output in {preset}")
            presets[preset] = contents
        if not images or not set(images).issubset(kernels):
            return False
        self._presets = presets
        self._kernel_specs = tuple(kernels.items())
        self._images = images
        self._outputs = tuple(sorted(kernels))
        self._force_main = explicit_config
        return True

    def _check_selection(self) -> None:
        if any(_read_text(p) != contents for p, contents in self._presets.items()):
            raise InitramfsRegenerateError("The selected mkinitcpio presets changed after preflight")
        super()._check_selection()

    def regenerate(self) -> None:
        binary = _subproc.find_executable("mkinitcpio") or "mkinitcpio"
        commands = [[binary, "-p", str(p)] for p in self._presets]
        self._build(commands, outputs=self._outputs)

    def _drop_in_path(self, path: str) -> Path:
        return self._conf_d / f"edid-wizard-{Path(path).stem}.conf"

    def _main(self) -> tuple[str, list[str]]:
        text = _read_text(self._conf_path)
        _check_markers(text, self._conf_path)

        def parse(line: str) -> list[str]:
            match = re.fullmatch(r"FILES\+=\(([^)]*)\)", line.strip())
            if not match:
                raise InitramfsRegenerateError(f"Unexpected managed configuration in {self._conf_path}")
            items = match[1].split()
            for item in items:
                _assert_safe_firmware_path(item)
            return items

        return text, _marker_block.extract_managed(text, begin=_BEGIN, end=_END, parser=parse)

    def _main_update(self, text: str, managed: list[str]) -> str:
        return _marker_block.rewrite_block(
            text, begin=_BEGIN, end=_END, body="\n".join(f"FILES+=({p})" for p in managed)
        )

    def register_firmware_file(self, path: str) -> None:
        _assert_safe_firmware_path(path)
        text, managed = self._main()
        if path in managed:
            return
        with self._changes() as files:
            if self._conf_d.is_dir() and not self._force_main:
                drop = self._drop_in_path(path)
                body = f"FILES+=({path})\n"
                if drop.exists() and _read_text(drop) != body:
                    raise InitramfsRegenerateError(f"Unrecognized mkinitcpio drop-in {drop}")
                files.write(drop, body)
            else:
                files.write(self._conf_path, self._main_update(text, managed + [path]))

    def is_firmware_file_registered(self, path: str) -> bool:
        _assert_safe_firmware_path(path)
        try:
            _, managed = self._main()
            drop = self._drop_in_path(path)
            return path in managed or (
                not self._force_main and not drop.is_symlink() and _read_text(drop) == f"FILES+=({path})\n"
            )
        except (OSError, ValueError, InitramfsRegenerateError):
            return False

    def unregister_firmware_file(self, path: str) -> None:
        _assert_safe_firmware_path(path)
        text, managed = self._main()
        drop = self._drop_in_path(path)
        if drop.exists() and _read_text(drop) != f"FILES+=({path})\n":
            raise InitramfsRegenerateError(f"Unrecognized mkinitcpio drop-in {drop}")
        with self._changes() as files:
            if path in managed:
                managed.remove(path)
                files.write(self._conf_path, self._main_update(text, managed))
            if drop.exists():
                files.remove(drop)


class BoosterBackend(_ImageBackend):
    """Keep one YAML extra_files scalar and remember any pre-existing value."""

    _ORIGINAL = "# Original scalar "
    _KEY = re.compile(r"""(?m)^(['"]?)extra_files\1[ \t]*:([^\r\n]*)(\r?\n|$)""")

    def __init__(
        self,
        *,
        config_path: str = "/etc/booster.yaml",
        modules_dir: str = "/usr/lib/modules",
    ) -> None:
        self._config_path = Path(config_path).absolute()
        self._modules_dir = Path(modules_dir)

    @classmethod
    def probe(cls) -> bool:
        return _subproc.find_executable("booster") is not None

    def bind_images(self, images: tuple[Path, ...]) -> bool:
        self._reset_binding()
        if not images:
            return False
        versions = {}
        for image in images:
            match = re.fullmatch(r"booster-(\w[\w.+-]*)\.img", image.name)
            if not match:
                return False
            name = match[1]
            if (self._modules_dir / name).is_dir():
                versions[image] = name
                continue
            matches = [p.parent.name for p in self._modules_dir.glob("*/pkgbase") if _read_text(p).strip() == name]
            if len(matches) != 1:
                return False
            versions[image] = matches[0]
        self._kernel_specs = tuple(versions.items())
        self._images = images
        return True

    def regenerate(self) -> None:
        if not self._kernel_specs:
            raise InitramfsRegenerateError("Booster requires a selected output and kernel version")
        binary = _subproc.find_executable("booster") or "booster"
        self._build(
            [
                [
                    binary,
                    "build",
                    "--force",
                    "--kernel-version",
                    version,
                    "--config",
                    str(self._config_path),
                    str(image),
                ]
                for image, version in self._kernel_specs
            ]
        )

    def _extract_managed(self, text: str) -> list[str]:
        _check_markers(text, self._config_path)

        def parse(line: str) -> list[str]:
            if not line.startswith("extra_files:"):
                return []
            return [entry.strip() for entry in line.split(":", 1)[1].split(",") if entry.strip()]

        return _marker_block.extract_managed(text, begin=_BEGIN, end=_END, parser=parse)

    def _parse(self, text: str) -> tuple[str, str, list[str], list[str]]:
        """Return the body template, original scalar, its values and owned additions."""
        managed = self._extract_managed(text)
        keys = list(self._KEY.finditer(text))
        if len(keys) > 1:
            raise InitramfsRegenerateError(
                f"Duplicate extra_files keys in Booster configuration {self._config_path}; "
                "expected a single top-level 'extra_files: /path/a,/path/b' scalar"
            )
        if re.search(
            r"""(?m)^(?:[ \t]*(?:\{|<<:|(?:\.\.\.|---|\?)(?:\s|$))|[ \t]+['"]?extra_files['"]?[ \t]*:)""", text
        ):
            raise InitramfsRegenerateError(
                f"Expected a single ordinary Booster mapping in {self._config_path} "
                "(no multi-document YAML, flow mapping, or indented extra_files; "
                "use top-level 'extra_files: /path/a,/path/b')"
            )
        if keys:
            # A plain YAML scalar can continue on the next indented line.
            tail = text[keys[0].end() :].splitlines()
            following = next((s for s in tail if s.strip() and not s.lstrip().startswith("#")), "")
            if following.startswith((" ", "\t")):
                raise InitramfsRegenerateError(
                    f"Unsupported nested or multiline Booster extra_files value in {self._config_path}: "
                    f"{following.strip()!r}; expected top-level 'extra_files: /path/a,/path/b'"
                )
        original = ""
        if any(line.strip() == _BEGIN for line in text.splitlines()):
            lines = _marker_block.extract_managed(text, begin=_BEGIN, end=_END, parser=lambda line: [line])
            if lines and lines[0].startswith(self._ORIGINAL):
                try:
                    stored = json.loads(lines.pop(0)[len(self._ORIGINAL) :])
                except ValueError as exc:
                    raise InitramfsRegenerateError(
                        f"Invalid saved Booster scalar in {self._config_path}"
                    ) from exc
                if not (isinstance(stored, list) and len(stored) == 2 and all(isinstance(x, str) for x in stored)):
                    raise InitramfsRegenerateError(f"Invalid saved Booster scalar in {self._config_path}")
                original = ":".join(stored)
            if not managed or not keys or lines != ["extra_files: " + ",".join(managed)]:
                raise InitramfsRegenerateError(
                    f"Unrecognized Booster managed data in {self._config_path}: {lines!r}; "
                    "expected 'extra_files: /path/a,/path/b'"
                )
        elif keys:
            original = keys[0][0]
            text = text[: keys[0].start()] + _BEGIN + "\n" + _END + "\n" + text[keys[0].end() :]
        inherited = []
        if original:
            scalar = self._KEY.fullmatch(original)
            if not scalar:
                raise InitramfsRegenerateError(
                    f"Invalid original Booster scalar in {self._config_path}: {original!r}"
                )
            # In YAML a comment requires separation. Splitting /keys/key#1
            # at '#' silently changed the path and dropped subsequent files.
            value = re.split(r"(?<!\S)#", scalar[2], maxsplit=1)[0].strip()
            if not value:
                raise InitramfsRegenerateError(
                    f"Unsupported nested Booster extra_files value in {self._config_path}: {original.strip()!r}; "
                    "expected comma-separated scalar 'extra_files: /path/a,/path/b'"
                )
            if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
                value = value[1:-1]
            if value:
                inherited = [p.strip() for p in value.split(",")]
                if any(not re.fullmatch(r"[\w.+/-]+", p) for p in inherited):
                    raise InitramfsRegenerateError(
                        f"Expected a comma-separated Booster extra_files scalar in {self._config_path}, "
                        f"got {value!r}"
                    )
            if managed:
                if len(managed) <= len(inherited) or managed[: len(inherited)] != inherited:
                    raise InitramfsRegenerateError(
                        f"Booster extra_files in {self._config_path} no longer matches saved scalar"
                    )
                managed = managed[len(inherited) :]
        if len(set(managed)) != len(managed) or set(managed).intersection(inherited):
            raise InitramfsRegenerateError(f"Duplicate Booster managed registration in {self._config_path}")
        for item in managed:
            _assert_safe_firmware_path(item)
        return text, original, inherited, managed

    def _update(self, path: str, *, remove: bool) -> None:
        _assert_safe_firmware_path(path)
        text, original, inherited, managed = self._parse(_read_text(self._config_path))
        if remove:
            if path not in managed:
                return
            managed.remove(path)
        elif path in managed:
            return
        elif path in inherited:
            raise InitramfsRegenerateError(f"Booster already has an unowned registration for {path}")
        else:
            managed.append(path)
        if managed:
            body = self._ORIGINAL + json.dumps(original.split(":", 1)) + "\n" if original else ""
            body += "extra_files: " + ",".join(inherited + managed)
            updated = _marker_block.rewrite_block(text, begin=_BEGIN, end=_END, body=body)
        elif original:
            lines = text.splitlines(keepends=True)
            start = next(i for i, line in enumerate(lines) if line.strip() == _BEGIN)
            end = next(i for i, line in enumerate(lines) if line.strip() == _END)
            updated = "".join(lines[:start] + [original] + lines[end + 1 :])
        else:
            updated = _marker_block.rewrite_block(text, begin=_BEGIN, end=_END, body="")
        with self._changes() as files:
            files.write(self._config_path, updated)

    def register_firmware_file(self, path: str) -> None:
        self._update(path, remove=False)

    def unregister_firmware_file(self, path: str) -> None:
        self._update(path, remove=True)

    def is_firmware_file_registered(self, path: str) -> bool:
        _assert_safe_firmware_path(path)
        try:
            _, _, _, managed = self._parse(_read_text(self._config_path))
            return path in managed
        except (OSError, ValueError, InitramfsRegenerateError):
            return False


def remember_firmware_registrations(image: InitramfsBackend, paths: tuple[str, ...]) -> None:
    """Join verified peer registrations to the current image rollback set.

    A builder may replace a peer hook independently of the image it writes.
    External adapters manage their own registration state in transaction().
    """
    if not paths or not isinstance(image, _ImageBackend):
        return
    files = image._files
    if files is None:
        raise InitramfsRegenerateError("Remember firmware registrations inside the active image transaction")
    for path in paths:
        if not image.is_firmware_file_registered(path):
            raise InitramfsRegenerateError(f"Firmware registration changed before building: {path}")
        if isinstance(image, _FileHookBackend):
            hook, _ = image._hook(path)
            files.remember(hook)
        elif isinstance(image, MkinitcpioBackend):
            if path in image._main()[1]:
                files.remember(image._conf_path)
            drop = image._drop_in_path(path)
            if not image._force_main and not drop.is_symlink() and _read_text(drop) == f"FILES+=({path})\n":
                files.remember(drop)
        elif isinstance(image, BoosterBackend):
            files.remember(image._config_path)


__all__ = [
    "InitramfsBackend",
    "DracutBackend",
    "UpdateInitramfsBackend",
    "MkinitcpioBackend",
    "BoosterBackend",
    "select_image_backend",
]
