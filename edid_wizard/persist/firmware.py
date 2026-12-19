"""Firmware persistence owns its loader, image builder and exact kernel mapping."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._bootloader_backends import BootloaderBackend, has_stored_kernel_arg
from .._errors import BootloaderInvocationError, InitramfsRegenerateError, PersistError
from .._initramfs_backends import (
    InitramfsBackend,
    firmware_search_prefixes,
    require_matching_loader,
    verify_regenerated_firmware,
)
from .._naming import extract_connector_suffix, validate_connector
from ._io import Transaction, remove_file
from ._kernel import custom_firmware_directory
from ._paths import FIRMWARE_DIR, GRACE_SCRIPT_DIR, GRACE_STATE_DIR, SERVICE_DIR, Paths
from ._result import InstallResult
from ._state import Installation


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
        raise ValueError(f"Ambiguous firmware selector {suffix} also matches {', '.join(collisions)}")


def _check_search_order(target: Path, releases: tuple[str, ...]) -> None:
    """Guard against a different EDID being selected when DRM probes after switch_root."""
    if target.parent.name != "edid":
        return
    root = target.parent.parent
    locations = []
    try:
        custom = custom_firmware_directory()
        if custom is not None and custom.resolve() != root.resolve():
            locations.append(custom)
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
            f"Firmware at {other} takes precedence over {target}. Resolve the conflict before proceeding."
        )


@dataclass
class FirmwareTarget:
    loader: BootloaderBackend
    image: InitramfsBackend
    arg: str
    path: str

    @classmethod
    def resolve(
        cls, record: Installation, bootloader: BootloaderBackend | None, initramfs: InitramfsBackend | None,
    ) -> FirmwareTarget:
        from . import firmware_backends

        if (bootloader is None) != (initramfs is None):
            raise ValueError("Pass both firmware backends together or neither")
        if bootloader is None or initramfs is None:
            bootloader, initramfs = firmware_backends(
                bootloader_name=record.bootloader, initramfs_name=record.initramfs,
            )
        names = (type(bootloader).__name__, type(initramfs).__name__)
        if (record.bootloader or record.initramfs) and names != (record.bootloader, record.initramfs):
            raise PersistError("The original bootloader and image builder are required")
        require_matching_loader(bootloader, initramfs)
        record.bootloader, record.initramfs = names
        return cls(bootloader, initramfs, get_firmware_kernel_param(record.connector), str(record.primary[0]))

    def preflight(self, *, replacing: bool) -> None:
        from . import require_firmware_support

        releases = require_firmware_support(self.image)
        _check_search_order(Path(self.path), releases)
        self.loader.preflight(self.arg)
        existing = self.loader.has_kernel_arg(self.arg)
        registered = self.image.is_firmware_file_registered(self.path)
        if existing is not replacing or registered is not replacing:
            raise PersistError("The firmware mapping or image registration does not match installation ownership")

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

    def verify(self, *, present: bool) -> None:
        mapped = self.loader.has_kernel_arg(self.arg) if present else has_stored_kernel_arg(self.loader, self.arg)
        if mapped is not present:
            raise BootloaderInvocationError(f"Could not verify bootloader mapping for {self.arg}")
        if self.image.is_firmware_file_registered(self.path) is not present:
            raise InitramfsRegenerateError(f"Could not verify image registration for {self.path}")
        if verify_regenerated_firmware(self.image, self.path, self._other_firmware) is not present:
            raise InitramfsRegenerateError(f"Could not verify generated image contents for {self.path}")
        if present:
            _check_search_order(Path(self.path), self.image.target_kernel_releases())

    def install(self) -> None:
        self.loader.add_kernel_arg(self.arg)
        self.image.register_firmware_file(self.path)
        if self.loader.supports_recovery_entry:
            self.loader.install_recovery_entry("drm.edid_firmware=")
            if not self.loader.has_recovery_entry():
                raise BootloaderInvocationError("Recovery entry did not verify")
        self.image.regenerate()
        self.verify(present=True)

    def remove(self, *, transaction: Transaction | None = None) -> None:
        # Discovery is repeated for each operation. A newly selected installation
        # can use the same adapter without owning the existing mapping.
        if has_stored_kernel_arg(self.loader, self.arg) is not True:
            raise BootloaderInvocationError(
                f"Cannot verify the original boot mapping for {self.arg}. Check the default boot entry before removal."
            )
        self.loader.remove_kernel_arg(self.arg)
        if self.loader.supports_recovery_entry:
            # The adapter keeps shared recovery assets until the last managed mapping is gone.
            self.loader.remove_recovery_entry()
        self.image.unregister_firmware_file(self.path)
        if transaction is None:
            remove_file(Path(self.path))
        else:
            transaction.consume(Path(self.path))
        self.image.regenerate()
        self.verify(present=False)


def install_firmware_edid(
    connector: str, edid_data: bytes, *, confirm: bool = False,
    firmware_dir: str = FIRMWARE_DIR, install_grace: bool = False,
    grace_service_dir: str = SERVICE_DIR, grace_script_dir: str = GRACE_SCRIPT_DIR,
    grace_state_dir: str = GRACE_STATE_DIR, initramfs: InitramfsBackend | None = None,
    bootloader: BootloaderBackend | None = None, expected_original: bytes | None = None,
    expected_previous_installation_id: str | None = None,
) -> InstallResult:
    """Commit a verified file, kernel mapping, image registration, image and supported recovery entry."""
    from ._manage import install

    roots = Paths(state=grace_state_dir, firmware=firmware_dir, services=grace_service_dir, scripts=grace_script_dir)
    return install(
        connector, edid_data, "firmware", roots, confirm=confirm, grace=install_grace,
        expected_original=expected_original, bootloader=bootloader, initramfs=initramfs,
        expected_previous_installation_id=expected_previous_installation_id,
    )


def remove_firmware_edid(
    connector: str, *, confirm: bool = False, firmware_dir: str = FIRMWARE_DIR,
    initramfs: InitramfsBackend | None = None, bootloader: BootloaderBackend | None = None,
    grace_state_dir: str = GRACE_STATE_DIR, expected_installation_id: str | None = None,
) -> bool:
    """Remove only the connector's recorded installation, using its original backend pair."""
    from ._manage import remove

    return remove(
        connector, "firmware", Paths(state=grace_state_dir, firmware=firmware_dir), confirm=confirm,
        expected_installation_id=expected_installation_id, bootloader=bootloader, initramfs=initramfs,
    )


def list_firmware_edids(
    *,
    firmware_dir: str = "/lib/firmware/edid",
) -> list[dict[str, Any]]:
    """List installed firmware EDID files.

    Returns a list of dicts, each containing:
      - ``connector``: the connector name (filename stem)
      - ``path``: :class:`~pathlib.Path` to the file
      - ``size``: file size in bytes
    """
    fw_dir = Path(firmware_dir)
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
