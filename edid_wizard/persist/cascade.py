"""Select writable live methods or the image builder tied to the active bootloader."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, replace

from .._backend_cascade import first_probing_backend, probing_backends
from .._bootloader_backends import (
    BootloaderBackend,
    GrubbyBackend,
    GrubMkconfigBackend,
    SystemdBootBackend,
    UpdateGrubBackend,
)
from .._errors import (
    ConfirmGateError,
    NoSupportedBootloaderError,
    NoSupportedInitramfsError,
    PersistError,
)
from .._extra_bootloaders import LimineBackend, RefindBackend
from .._immutable import check_firmware_host_allowed
from .._initramfs_backends import (
    BoosterBackend,
    DracutBackend,
    InitramfsBackend,
    MkinitcpioBackend,
    UpdateInitramfsBackend,
)
from .._logging import get_logger
from .._ostree_backends import RpmOstreeBootBackend, RpmOstreeInitramfsBackend
from .._subprocess import find_executable
from .._uki_backends import UkiBootBackend, UkiInitramfsBackend
from . import _paths
from ._paths import Paths, _debugfs_path_for_connector, effective_firmware_dir

logger = get_logger(__name__)


_BOOTLOADER_BACKEND_CASCADE: tuple[type[BootloaderBackend], ...] = (
    RpmOstreeBootBackend,
    GrubbyBackend,
    UkiBootBackend,
    SystemdBootBackend,
    LimineBackend,
    RefindBackend,
    UpdateGrubBackend,
    GrubMkconfigBackend,
)
_INITRAMFS_BACKEND_CASCADE: tuple[type[InitramfsBackend], ...] = (
    RpmOstreeInitramfsBackend,
    UkiInitramfsBackend,
    DracutBackend,
    UpdateInitramfsBackend,
    MkinitcpioBackend,
    BoosterBackend,
)


def _status_probe_err(cls: type, err: BaseException) -> None:
    logger.debug(
        "%s.probe() raised in status path — treating as not-present: %s",
        cls.__name__, err,
    )


def _status_construct_err(cls: type, err: BaseException) -> None:
    logger.debug(
        "%s() constructor raised in status path — "
        "treating as not-present: %s", cls.__name__, err,
    )


def _resolve_status_bootloader_backend() -> BootloaderBackend | None:
    """R-S25-2 status-query helper: best-effort bootloader-backend probe.

    Same cascade as `auto_select_method`, but read-only:
    - any probe that raises is swallowed + logged + treated as not-present.
    - the no-backend case returns None instead of raising
      NoSupportedBootloaderError.

    Status queries must be tolerant — a host with no supported
    bootloader still needs to report whatever signals it CAN compute
    (the on-disk firmware file, the systemd service, /proc/cmdline,
    etc.), so we degrade gracefully rather than abort the whole status.
    """
    return first_probing_backend(
        _BOOTLOADER_BACKEND_CASCADE,
        on_probe_error=_status_probe_err,
        on_construct_error=_status_construct_err,
    )


def _resolve_status_initramfs_backend() -> InitramfsBackend | None:
    """R-S25-2 status-query helper: best-effort initramfs-backend probe.

    Mirror of `_resolve_status_bootloader_backend` for the initramfs
    cascade. Returns None when no backend probes True instead of
    raising NoSupportedInitramfsError.
    """
    return first_probing_backend(
        _INITRAMFS_BACKEND_CASCADE,
        on_probe_error=_status_probe_err,
        on_construct_error=_status_construct_err,
    )


def firmware_backends(
    *, bootloader_name: str = "", initramfs_name: str = "",
) -> tuple[BootloaderBackend, InitramfsBackend]:
    """Resolve firmware independently of debugfs. Optional names pin existing ownership."""
    from .._initramfs_backends import select_image_backend

    check_firmware_host_allowed()

    def _select_probe_err(cls: type, err: BaseException) -> None:
        logger.warning(
            "%s.probe() raised — treating as not-present: %s",
            cls.__name__, err,
        )

    def _bootloader_construct_err(cls: type, err: BaseException) -> None:
        if isinstance(err, PermissionError):
            raise err
        logger.error(
            "%s() constructor raised during firmware-backend selection: %s",
            cls.__name__, err,
        )
        raise NoSupportedBootloaderError(
            f"Bootloader backend {cls.__name__} probed True but its "
            f"constructor raised {type(err).__name__}: {err}"
        ) from err

    def _initramfs_construct_err(cls: type, err: BaseException) -> None:
        if isinstance(err, PermissionError):
            raise err
        logger.error(
            "%s() constructor raised during firmware-backend selection: %s",
            cls.__name__, err,
        )
        raise NoSupportedInitramfsError(
            f"Initramfs backend {cls.__name__} probed True but its "
            f"constructor raised {type(err).__name__}: {err}"
        ) from err

    bootloader = first_probing_backend(
        (cls for cls in _BOOTLOADER_BACKEND_CASCADE if not bootloader_name or cls.__name__ == bootloader_name),
        on_probe_error=_select_probe_err,
        on_construct_error=_bootloader_construct_err,
        propagate_permission_errors=True,
    )
    if bootloader is None:
        raise NoSupportedBootloaderError(
            "No supported bootloader manager found on this system. "
            "The firmware install path requires one of: rpm-ostree, grubby, "
            "UKI (systemd-boot), systemd-boot (active), Limine, rEFInd, "
            "update-grub, or grub-mkconfig. "
            "Manual install: add `drm.edid_firmware=<conn>:edid/<file>` "
            "to your kernel cmdline and embed the EDID file in the "
            "initramfs."
        )

    candidates = list(probing_backends(
        (cls for cls in _INITRAMFS_BACKEND_CASCADE if not initramfs_name or cls.__name__ == initramfs_name),
        on_probe_error=_select_probe_err,
        on_construct_error=_initramfs_construct_err,
        propagate_permission_errors=True,
    ))
    if not candidates:
        raise NoSupportedInitramfsError(
            "No supported initramfs manager found. "
            "Expected rpm-ostree, UKI, dracut, update-initramfs, mkinitcpio, or booster."
        )
    return bootloader, select_image_backend(bootloader, candidates)


def auto_select_method(
    connector: str | None = None,
) -> tuple[str, BootloaderBackend | None, InitramfsBackend | None, bool]:
    """Choose a method for a new install. Never use this to infer existing ownership."""
    from . import _run, detect_lockdown_mode, probe_debugfs_writable, require_firmware_support

    def available(cmd: list[str]) -> bool:
        try:
            return _run(cmd).returncode == 0
        except PermissionError:
            raise
        except (OSError, subprocess.TimeoutExpired):
            return False

    if detect_lockdown_mode() is None and (
        connector is None or probe_debugfs_writable(_debugfs_path_for_connector(connector))
    ):
        if available(["udevadm", "version"]):
            return "udev", None, None, False
        if available(["systemctl", "--version"]):
            return "systemd", None, None, False

    bootloader, initramfs = firmware_backends()
    require_firmware_support(initramfs)
    return "firmware", bootloader, initramfs, bool(bootloader.supports_recovery_entry)


@dataclass(frozen=True)
class InstallReview:
    """The same resolved installation choices for the browser and the CLI."""

    paths: tuple[str, ...]
    parameter: str | None
    boot_targets: tuple[str, ...]
    sha256: str


def installation_review(
    connector: str, original: bytes, candidate: bytes, *, previous: str | None, method: str,
    grace: bool, oneshot: bool, loader: BootloaderBackend | None, image: InitramfsBackend | None, recovery: bool,
) -> InstallReview:
    """Bind the selected outputs as well as the builder and recovery policy.

    Boot targets may share a release or an initrd. Keep their order, including
    early microcode, and record each builder output with its own release.
    """
    from . import get_firmware_kernel_param, planned_paths
    from ._io import encode_json
    from ._state import digest

    paths = tuple(str(p) for p in planned_paths(connector, method, grace=grace, oneshot=oneshot))
    parameter = get_firmware_kernel_param(connector) if method == "firmware" else None
    entries: list[tuple[str, str, tuple[str, ...], bool]] = []
    outputs: list[tuple[str, str]] = []
    releases: tuple[str, ...] = ()
    if method == "firmware":
        read_targets = getattr(loader, "boot_targets", None)
        if callable(read_targets):
            for target in read_targets():
                entries.append((str(target.kernel), str(target.initrd), tuple(str(p) for p in target.microcode),
                                bool(getattr(target, "canonical_first", False))))
        read_images = getattr(image, "target_image_releases", None)
        read_releases = getattr(image, "target_kernel_releases", None)
        if callable(read_images):
            outputs = [(str(path), release) for path, release in read_images()]
        elif callable(read_releases):
            # External adapters may expose only a list of kernel releases.
            releases = tuple(read_releases())
    plan = {
        "connector": connector, "active": digest(original), "candidate": digest(candidate),
        "previous": previous or "", "method": method, "grace": grace, "oneshot": oneshot,
        "paths": paths, "parameter": parameter, "recovery": recovery,
        "loader": type(loader).__name__ if loader is not None else None,
        "image": type(image).__name__ if image is not None else None,
        "entries": entries, "outputs": outputs, "releases": releases,
    }
    labels = [
        f"Kernel {kernel} with initramfs {initrd}" + (" and microcode " + ", ".join(early) if early else "")
        + (" with /lib/firmware searched first" if first else "")
        for kernel, initrd, early, first in entries
    ]
    labels.extend(f"Rebuild {path} for Linux {release}" for path, release in outputs)
    labels.extend(f"Linux release {release}" for release in releases)
    return InstallReview(paths, parameter, tuple(labels), digest(encode_json(["install-review-v1", plan])))


def preflight_install(
    connector: str, method: str = "auto", *, grace: bool = False,
) -> tuple[str, BootloaderBackend | None, InitramfsBackend | None, bool]:
    """Resolve and check a proposed installation without writing any configuration.

    A preview cannot reserve ownership. Installers repeat target and state checks
    under the connector lock and verify the outcomes after making changes.
    """
    from .._lockdown import require_debugfs_unlocked
    from .._naming import validate_connector
    from . import (
        _run,
        auto_select_method,
        check_firmware_selector,
        detect_lockdown_mode,
        firmware_backends,
        get_firmware_kernel_param,
        probe_debugfs_writable,
        require_firmware_support,
    )

    validate_connector(connector)
    if method == "auto":
        method, loader, image, recovery = auto_select_method(connector)
    elif method == "firmware":
        loader, image = firmware_backends()
        require_firmware_support(image)
        recovery = bool(loader.supports_recovery_entry)
    elif method in ("udev", "systemd"):
        require_debugfs_unlocked(detect_lockdown_mode(), method)
        if not probe_debugfs_writable(_debugfs_path_for_connector(connector)):
            raise ValueError("The selected connector has no available debugfs override endpoint")
        tool = ["udevadm", "version"] if method == "udev" else ["systemctl", "--version"]
        if _run(tool).returncode:
            raise ValueError(f"{method} cannot be installed because {tool[0]} is unavailable")
        if method == "udev" and grace and (
            not _paths.uses_systemd_udev() or find_executable("systemctl") is None
        ):
            raise ValueError(
                "udev with next-boot trial recovery (--grace) requires systemd, which is not active on this host. "
                "Use explicit --oneshot for an immediate trial on this boot, or --no-grace if already tested live."
            )
        return method, None, None, False
    else:
        raise ValueError(f"Unknown persistence method: {method}")
    if method == "firmware":
        if loader is None or image is None:
            raise NoSupportedInitramfsError("The firmware installation requires a bootloader and image builder")
        check_firmware_selector(connector)
        loader.preflight(get_firmware_kernel_param(connector))
    return method, loader, image, recovery


def preflight_candidate(
    connector: str, data: bytes, method: str, *, expected_original: bytes, grace: bool = False,
    oneshot: bool = False, bootloader: BootloaderBackend | None = None, initramfs: InitramfsBackend | None = None,
    roots: Paths | None = None,
) -> str | None:
    """Check a resolved method against actual ownership and return the installation it would replace.

    Use the method and backends returned by preflight_install. No lock files,
    directories, configuration or backups are created by this advisory check.
    """
    from .._naming import validate_connector
    from ._io import check_pending
    from ._manage import prepare_record
    from ._safety import _validate_edid_data
    from .firmware import FirmwareTarget

    validate_connector(connector)
    _validate_edid_data(data)
    if method not in ("firmware", "systemd", "udev"):
        raise ValueError("Select a supported installation method before checking this EDID")
    if oneshot and (grace or method != "udev"):
        raise ValueError("One-shot requires udev and cannot be combined with grace")
    if method == "udev" and grace and (
        not _paths.uses_systemd_udev() or find_executable("systemctl") is None
    ):
        raise ValueError(
            "udev with next-boot trial recovery (--grace) requires systemd, which is not active on this host. "
            "Use explicit --oneshot for an immediate trial on this boot, or --no-grace if already tested live."
        )
    if roots is None:
        roots = Paths()
        if method == "firmware":
            resolved_fw = effective_firmware_dir(roots.firmware, bootloader=bootloader, initramfs=initramfs)
            if resolved_fw != roots.firmware:
                roots = replace(roots, firmware=resolved_fw)
    try:
        check_pending(connector, roots)
        record, previous, _, _ = prepare_record(
            connector, data, method, roots, grace=grace, oneshot=oneshot, expected_original=expected_original,
        )
        if method == "firmware":
            target = FirmwareTarget.resolve(record, bootloader, initramfs)
            target.preflight(replacing=previous is not None)
    except ConfirmGateError:
        # Keep the specific refusal even when a system setting was unreadable.
        raise
    except (PermissionError, PersistError) as exc:
        if isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
            raise PermissionError(
                "Cannot verify the installation or its backup. Ask an administrator to run the dry run."
            ) from exc
        raise
    return previous.installation_id if previous else None
