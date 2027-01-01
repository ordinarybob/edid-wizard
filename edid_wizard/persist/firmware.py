"""Firmware persistence owns its loader, image builder and exact kernel mapping."""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._bootloader_backends import (
    BootloaderBackend,
    FirmwareMappings,
    _has_managed_mappings,
    expected_firmware_mappings,
    has_stored_kernel_arg,
    verify_firmware_mappings,
)
from .._errors import BootloaderInvocationError, InitramfsRegenerateError, PersistError
from .._immutable import check_firmware_host_allowed
from .._initramfs_backends import (
    InitramfsBackend,
    default_search_releases,
    firmware_search_prefixes,
    remember_firmware_registrations,
    require_matching_loader,
    verify_regenerated_firmware,
)
from .._naming import extract_connector_suffix, validate_connector
from ..backup import _read_file
from ..layout import MAX_EDID
from . import _kernel
from ._io import Snapshot, Transaction, remove_file
from ._kernel import custom_firmware_directory
from ._paths import (
    FIRMWARE_DIR,
    GRACE_SCRIPT_DIR,
    GRACE_STATE_DIR,
    SERVICE_DIR,
    Paths,
    effective_firmware_dir,
)
from ._result import InstallResult
from ._state import Installation, digest, iter_journals
from .cascade import InstallReview, installation_review


def _check_firmware_journals(state_dir: str) -> None:
    """A first install can have a mapping and registration before it publishes an owner."""
    for connector, path in iter_journals(state_dir):
        try:
            entry = json.loads(_read_file(path, 2 * 1024 * 1024))
            if entry["connector"] != connector or entry["method"] not in {"firmware", "systemd", "udev"}:
                raise ValueError("Unknown transaction identity")
        except FileNotFoundError:
            continue  # A concurrent local transaction completed during discovery.
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise PersistError(f"Cannot determine whether a firmware transaction is pending at {path}") from exc
        if entry["method"] == "firmware":
            raise PersistError(f"Incomplete firmware transaction for {connector}. Recovery record: {path}")


def check_firmware_selector(connector: str) -> None:
    """The kernel selector omits the card and matches connector name prefixes."""
    from . import list_drm_connectors

    suffix = extract_connector_suffix(connector)
    inventory = list_drm_connectors()
    if connector not in inventory:
        raise ValueError(f"The selected connector is not present: {connector}")
    collisions = [
        name for name in inventory
        if name != connector and extract_connector_suffix(name).startswith(suffix)
    ]
    if collisions:
        raise ValueError(
            f"Ambiguous firmware selector {suffix} also matches {', '.join(collisions)}. "
            "Firmware boot parameters omit the card number and match connector prefixes; "
            "resolve the conflicting connector or check live methods with sudo edid-wizard persist-status."
        )


def _check_search_order(
    target: Path, releases: tuple[str, ...], image: InitramfsBackend | None = None,
) -> None:
    """Guard against a different EDID being selected when DRM probes after switch_root."""
    if target.parent.name != "edid":
        return
    root = target.parent.parent
    releases = default_search_releases(image, releases)
    locations = []
    try:
        # The running parameter can differ from every selected next-boot entry.
        custom = custom_firmware_directory()
        if custom is None or custom.resolve() != root.resolve():
            if custom is not None:
                locations.append(custom)
            releases = (*releases, _kernel._running_release())
    except (OSError, RuntimeError) as error:
        raise PersistError("Cannot check the running firmware_class.path") from error
    locations.extend(root / part for release in releases for part in firmware_search_prefixes(release))
    for directory in dict.fromkeys(locations):
        other = directory / "edid" / target.name
        try:
            other.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise PersistError(f"Cannot check the higher-priority firmware path {other}") from error
        raise PersistError(
            f"Firmware at {other} takes precedence over {target}. "
            "Move or remove the conflicting file before installing or retrying."
        )


def _verify_image_file(
    image: InitramfsBackend,
    path: str,
    preserve: Callable[[str], bool],
    *,
    expected_bytes: bytes | None = None,
    expected_sha256: str | None = None,
) -> bool | None:
    """Pass caller-pinned expectations when the backend's verify_firmware_file supports them."""
    params: Mapping[str, inspect.Parameter]
    try:
        params = inspect.signature(image.verify_firmware_file).parameters
    except (TypeError, ValueError):
        params = {}
    if (
        (expected_bytes is not None and "expected_bytes" in params)
        or (expected_sha256 is not None and "expected_sha256" in params)
    ):
        kwargs: dict[str, Any] = {}
        if "preserve" in params:
            kwargs["preserve"] = preserve
        if expected_bytes is not None and "expected_bytes" in params:
            kwargs["expected_bytes"] = expected_bytes
        if expected_sha256 is not None and "expected_sha256" in params:
            kwargs["expected_sha256"] = expected_sha256
        return image.verify_firmware_file(path, **kwargs)
    return verify_regenerated_firmware(image, path, preserve)


@dataclass
class FirmwareTarget:
    loader: BootloaderBackend
    image: InitramfsBackend
    arg: str
    path: str
    expected_sha256: str | None = None

    @classmethod
    def resolve(
        cls, record: Installation, bootloader: BootloaderBackend | None, initramfs: InitramfsBackend | None,
    ) -> FirmwareTarget:
        if (bootloader is None) != (initramfs is None):
            raise ValueError("Pass both firmware backends together or neither")
        # Preview is advisory. Every writer repeats discovery under the shared firmware lock.
        _check_firmware_journals(record.roots.state)
        return cls._select(record, bootloader, initramfs)

    @classmethod
    def _select(
        cls, record: Installation, bootloader: BootloaderBackend | None, initramfs: InitramfsBackend | None,
    ) -> FirmwareTarget:
        """Bind a writer or recheck the boot selection inside a locked confirmation."""
        from . import firmware_backends

        if bootloader is None or initramfs is None:
            bootloader, initramfs = firmware_backends(
                bootloader_name=record.bootloader, initramfs_name=record.initramfs,
            )
        names = (type(bootloader).__name__, type(initramfs).__name__)
        if (record.bootloader or record.initramfs) and names != (record.bootloader, record.initramfs):
            raise PersistError("The original bootloader and image builder are required")
        require_matching_loader(bootloader, initramfs)
        if not record.bootloader:
            record.bootloader, record.initramfs = names
        expected_sha256 = record.sha256 if record.sha256 and not record.rehearsal else None
        return cls(
            bootloader,
            initramfs,
            get_firmware_kernel_param(record.connector),
            str(record.primary[0]),
            expected_sha256=expected_sha256,
        )

    def review(
        self, record: Installation, active: bytes, candidate: bytes, previous: str | None,
    ) -> InstallReview:
        """Rebuild the approved plan from the adapters bound to this transaction."""
        return installation_review(
            record.connector, active, candidate, previous=previous, method=record.method,
            grace=record.grace, oneshot=False, loader=self.loader, image=self.image,
            recovery=bool(self.loader.supports_recovery_entry),
        )

    def removal_review(self, record: Installation) -> InstallReview:
        """Review saved firmware and selected boot outputs without requiring an attached display."""
        name = record.connector
        if has_stored_kernel_arg(self.loader, self.arg) is not True:
            raise PersistError(f"Cannot verify the saved firmware mapping for {name}")
        if self.image.is_firmware_file_registered(self.path) is not True:
            raise PersistError(f"Cannot verify the saved firmware registration for {name}")
        saved = Snapshot.capture(Path(self.path), limit=MAX_EDID)
        if not saved or digest(saved.data) != record.sha256:
            raise PersistError(f"Cannot verify the installed firmware for {name}")
        return self.review(record, record.baseline(), saved.data, record.installation_id)

    def preflight(self, *, replacing: bool) -> None:
        from . import require_firmware_support

        check_firmware_host_allowed()
        releases = require_firmware_support(self.image)
        _check_search_order(Path(self.path), releases, self.image)
        self.loader.preflight(self.arg)
        existing = self.loader.has_kernel_arg(self.arg)
        registered = self.image.is_firmware_file_registered(self.path)
        if existing is not replacing or registered is not replacing:
            raise PersistError(
                "The firmware mapping or image registration does not match installation ownership. "
                "Run sudo edid-wizard persist-status to inspect existing boot settings before retrying."
            )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # The two adapters snapshot source and generated artifacts, including all target images.
        require_matching_loader(self.loader, self.image)
        with self.loader.transaction(), self.image.transaction(self.path):
            yield

    def _other_firmware(self, path: str) -> bool:
        if path == self.path:
            return False
        if self.image.is_firmware_file_registered(path):
            return True
        # A removed registration can leave another display relying on the
        # existing initrd until this unrelated regeneration.
        try:
            arg = get_firmware_kernel_param(Path(path).stem)
        except ValueError:
            return False
        return self.loader.has_kernel_arg(arg) is not False

    def verify(self, *, present: bool, peers: tuple[str, ...] = (), shared_recovery: bool = False) -> None:
        def preserve(path: str) -> bool:
            # A mapping can name a manual file whose stem is not a connector.
            return path in peers or self._other_firmware(path)

        mapped = self.loader.has_kernel_arg(self.arg) if present else has_stored_kernel_arg(self.loader, self.arg)
        if mapped is not present:
            raise BootloaderInvocationError(f"Could not verify bootloader mapping for {self.arg}")
        if self.image.is_firmware_file_registered(self.path) is not present:
            raise InitramfsRegenerateError(f"Could not verify image registration for {self.path}")
        expected_bytes: bytes | None = None
        expected_sha256: str | None = self.expected_sha256 if present else None
        if present:
            target_file = Path(self.path)
            if target_file.is_file():
                try:
                    raw = target_file.read_bytes()
                    if expected_sha256 is None or digest(raw) == expected_sha256:
                        expected_bytes = raw
                except OSError:
                    expected_bytes = None
        if _verify_image_file(
            self.image,
            self.path,
            preserve,
            expected_bytes=expected_bytes,
            expected_sha256=expected_sha256,
        ) is not present:
            raise InitramfsRegenerateError(f"Could not verify generated image contents for {self.path}")
        if present:
            _check_search_order(Path(self.path), self.image.target_kernel_releases(), self.image)
        if (
            (present or shared_recovery) and self.loader.supports_recovery_entry
            and not self.loader.has_recovery_entry()
        ):
            raise BootloaderInvocationError("Recovery entry did not verify")

    @contextmanager
    def _regenerating(self, *, present: bool) -> Iterator[FirmwareMappings | None]:
        # Capture peers before changing either adapter. A builder can alter
        # the loader or a registration even when every image still looks right.
        expected = expected_firmware_mappings(self.loader, self.arg, remove=not present)
        peers = expected.peer_paths if expected is not None else ()
        registered = tuple(path for path in peers if self.image.is_firmware_file_registered(path))
        # A replacement may reuse its unchanged hook without writing it.
        existing = (self.path,) if present and self.image.is_firmware_file_registered(self.path) else ()
        remember_firmware_registrations(self.image, registered + existing)
        yield expected
        # An injected adapter can expose recovery without enumerating mappings.
        kept_recovery = (
            expected is None and not present and self.loader.supports_recovery_entry
            and self.loader.has_recovery_entry()
        )
        self.image.regenerate()
        surviving = verify_firmware_mappings(self.loader, expected)
        for path in registered:
            if not self.image.is_firmware_file_registered(path):
                raise InitramfsRegenerateError(f"Regeneration lost firmware registration for {path}")
        self.verify(present=present, peers=peers, shared_recovery=surviving or kept_recovery)

    def install(self) -> None:
        with self._regenerating(present=True):
            self.loader.add_kernel_arg(self.arg)
            self.image.register_firmware_file(self.path)
            if self.loader.supports_recovery_entry:
                self.loader.install_recovery_entry("drm.edid_firmware=")
                if not self.loader.has_recovery_entry():
                    raise BootloaderInvocationError("Recovery entry did not verify")

    def remove(self, *, transaction: Transaction | None = None) -> None:
        # Discovery is repeated for each operation. A newly selected installation
        # can use the same adapter without owning the existing mapping.
        if has_stored_kernel_arg(self.loader, self.arg) is not True:
            raise BootloaderInvocationError(
                f"Cannot verify the original boot mapping for {self.arg}. Check the default boot entry before removal."
            )
        with self._regenerating(present=False) as expected:
            self.loader.remove_kernel_arg(self.arg)
            if self.loader.supports_recovery_entry and _should_remove_recovery_entry(self.loader, expected):
                # The adapter keeps shared recovery assets until the last managed mapping is gone.
                self.loader.remove_recovery_entry()
            self.image.unregister_firmware_file(self.path)
            if transaction is None:
                remove_file(Path(self.path))
            else:
                transaction.consume(Path(self.path))


def _should_remove_recovery_entry(
    loader: BootloaderBackend, expected: FirmwareMappings | None,
) -> bool:
    if expected is None:
        return True
    from .._extra_bootloaders import LimineBackend, RefindBackend
    from .._uki_backends import UkiBootBackend

    if isinstance(loader, (LimineBackend, RefindBackend, UkiBootBackend)):
        return not _has_managed_mappings(expected.entries)
    return True


def install_firmware_edid(
    connector: str, edid_data: bytes, *, confirm: bool = False,
    firmware_dir: str = FIRMWARE_DIR, install_grace: bool = False,
    grace_service_dir: str = SERVICE_DIR, grace_script_dir: str = GRACE_SCRIPT_DIR,
    grace_state_dir: str = GRACE_STATE_DIR, initramfs: InitramfsBackend | None = None,
    bootloader: BootloaderBackend | None = None, expected_original: bytes | None = None,
    expected_previous_installation_id: str | None = None, review_sha256: str | None = None,
    allow_experimental: bool = False,
) -> InstallResult:
    """Commit a verified file, kernel mapping, image registration, image and supported recovery entry."""
    from ._manage import install

    resolved_fw = effective_firmware_dir(firmware_dir, bootloader=bootloader, initramfs=initramfs)
    roots = Paths(state=grace_state_dir, firmware=resolved_fw, services=grace_service_dir, scripts=grace_script_dir)
    extra: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    return install(
        connector, edid_data, "firmware", roots, confirm=confirm, grace=install_grace,
        expected_original=expected_original, bootloader=bootloader, initramfs=initramfs,
        expected_previous_installation_id=expected_previous_installation_id, reviewed_firmware=review_sha256,
        **extra,
    )


def remove_firmware_edid(
    connector: str, *, confirm: bool = False, firmware_dir: str = FIRMWARE_DIR,
    initramfs: InitramfsBackend | None = None, bootloader: BootloaderBackend | None = None,
    grace_state_dir: str = GRACE_STATE_DIR, expected_installation_id: str | None = None,
) -> bool:
    """Remove only the connector's recorded installation, using its original backend pair."""
    from ._manage import remove

    resolved_fw = effective_firmware_dir(firmware_dir, bootloader=bootloader, initramfs=initramfs)
    return remove(
        connector, "firmware", Paths(state=grace_state_dir, firmware=resolved_fw), confirm=confirm,
        expected_installation_id=expected_installation_id, bootloader=bootloader, initramfs=initramfs,
    )


def list_firmware_edids(
    *,
    firmware_dir: str = FIRMWARE_DIR,
) -> list[dict[str, Any]]:
    """List installed firmware EDID files.

    Returns a list of dicts, each containing:
      - ``connector``: the connector name (filename stem)
      - ``path``: :class:`~pathlib.Path` to the file
      - ``size``: file size in bytes
    """
    fw_dir = Path(effective_firmware_dir(firmware_dir))
    if not fw_dir.is_dir():
        return []

    results: list[dict[str, Any]] = []
    for entry in sorted(fw_dir.iterdir()):
        if entry.is_file() and entry.suffix == ".bin":
            results.append(
                {
                    "connector": entry.stem,
                    "path": entry,
                    "size": entry.stat().st_size,
                }
            )
    return results


def get_firmware_kernel_param(connector: str) -> str:
    """Return the kernel parameter string needed for firmware EDID.

    The connector name is expected in full DRM format (e.g. ``card0-HDMI-A-1``).
    The kernel parameter uses only the type-port suffix.

    >>> get_firmware_kernel_param("card0-HDMI-A-1")
    'drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin'

    Raises:
        ValueError: If the connector name is invalid.
    """
    validate_connector(connector)
    suffix = extract_connector_suffix(connector)
    return f"drm.edid_firmware={suffix}:edid/{connector}.bin"
