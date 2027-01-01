"""Select writable live methods or the image builder tied to the active bootloader."""

from __future__ import annotations

import inspect
import subprocess
from collections.abc import Sequence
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

_BACKEND_LABELS: dict[str, str] = {
    "RpmOstreeBootBackend": "rpm-ostree",
    "GrubbyBackend": "grubby",
    "UkiBootBackend": "UKI (systemd-boot)",
    "SystemdBootBackend": "systemd-boot",
    "LimineBackend": "Limine",
    "RefindBackend": "rEFInd",
    "UpdateGrubBackend": "update-grub",
    "GrubMkconfigBackend": "grub-mkconfig",
    "RpmOstreeInitramfsBackend": "rpm-ostree",
    "UkiInitramfsBackend": "UKI",
    "DracutBackend": "dracut",
    "UpdateInitramfsBackend": "update-initramfs",
    "MkinitcpioBackend": "mkinitcpio",
    "BoosterBackend": "booster",
}


def _backend_label(cls: type) -> str:
    return _BACKEND_LABELS.get(cls.__name__, "unknown backend")


def _probe_live_eligibility(
    connector: str | None = None,
    *,
    propagate_permission_errors: bool = False,
) -> tuple[list[str], list[str]]:
    """Return usable live methods (in preference order) and reasons others were skipped."""
    from . import _run, detect_lockdown_mode, probe_debugfs_writable

    skip_reasons: list[str] = []
    mode = detect_lockdown_mode()
    if mode == "unknown":
        skip_reasons.append(
            "kernel lockdown status could not be verified at /sys/kernel/security/lockdown"
        )
        return [], skip_reasons
    if mode is not None:
        skip_reasons.append(
            f"kernel lockdown is active (mode: {mode}), which blocks debugfs writes for systemd and udev"
        )
        return [], skip_reasons

    if connector is not None:
        try:
            writable = probe_debugfs_writable(_debugfs_path_for_connector(connector))
        except PermissionError:
            if propagate_permission_errors:
                raise
            skip_reasons.append(
                f"debugfs override endpoint for {connector} could not be inspected with current permissions"
            )
            return [], skip_reasons
        if not writable:
            skip_reasons.append(f"no writable debugfs override endpoint was found for {connector}")
            return [], skip_reasons

    def tool_available(cmd: list[str]) -> bool:
        try:
            return _run(cmd).returncode == 0
        except PermissionError:
            if propagate_permission_errors:
                raise
            skip_reasons.append(f"permission denied running {cmd[0]}")
            return False
        except (OSError, subprocess.TimeoutExpired):
            skip_reasons.append(f"{cmd[0]} is unavailable")
            return False

    available: list[str] = []
    systemd_active = _paths.uses_systemd_udev()
    if systemd_active and tool_available(["systemctl", "--version"]):
        available.append("systemd")
    elif not systemd_active:
        skip_reasons.append("systemd is not active on this host")

    if tool_available(["udevadm", "version"]):
        available.append("udev")

    if "systemd" not in available and not systemd_active and tool_available(["systemctl", "--version"]):
        available.append("systemd")

    return available, skip_reasons


def format_live_alternatives_advice(connector: str | None = None) -> str:
    """Summarize verified live-method alternatives without recommending blocked methods."""
    try:
        available, skip_reasons = _probe_live_eligibility(connector, propagate_permission_errors=False)
    except (OSError, ValueError):
        return ""
    if available:
        flags = " or ".join(f"--method {name}" for name in available)
        return f"Available live alternative(s): {flags}."
    if skip_reasons:
        return (
            "Live methods (systemd/udev) are also unavailable: "
            + "; ".join(dict.fromkeys(skip_reasons))
            + "."
        )
    return "Live methods (systemd/udev) are unavailable on this host."


def _manual_firmware_example(connector: str | None) -> str:
    from .._naming import extract_connector_suffix

    if connector:
        try:
            suffix = extract_connector_suffix(connector)
            return f"drm.edid_firmware={suffix}:edid/{connector}.bin"
        except ValueError:
            pass
    return "drm.edid_firmware=HDMI-A-1:edid/card1-HDMI-A-1.bin"


def _format_skip_details(
    *,
    live_skip_reasons: Sequence[str],
    probe_errors: Sequence[str],
    connector: str | None,
) -> str:
    parts: list[str] = []
    if probe_errors:
        parts.append("Probe details: " + "; ".join(probe_errors) + ".")
    if live_skip_reasons:
        parts.append("Live methods skipped: " + "; ".join(dict.fromkeys(live_skip_reasons)) + ".")
    advice = format_live_alternatives_advice(connector)
    if advice:
        parts.append(advice)
    return " ".join(parts)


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
    *,
    bootloader_name: str = "",
    initramfs_name: str = "",
    live_skip_reasons: Sequence[str] = (),
    connector: str | None = None,
) -> tuple[BootloaderBackend, InitramfsBackend]:
    """Resolve firmware independently of debugfs. Optional names pin existing ownership."""
    from .._initramfs_backends import select_image_backend

    check_firmware_host_allowed()
    probe_errors: list[str] = []

    def _select_probe_err(cls: type, err: BaseException) -> None:
        logger.warning(
            "%s.probe() raised — treating as not-present: %s",
            cls.__name__, err,
        )
        probe_errors.append(f"{_backend_label(cls)}: {err}")

    def _bootloader_construct_err(cls: type, err: BaseException) -> None:
        if isinstance(err, PermissionError):
            raise err
        logger.error(
            "%s() constructor raised during firmware-backend selection: %s",
            cls.__name__, err,
        )
        extra = _format_skip_details(
            live_skip_reasons=live_skip_reasons,
            probe_errors=probe_errors,
            connector=connector,
        )
        suffix = f" {extra}" if extra else ""
        raise NoSupportedBootloaderError(
            f"The {_backend_label(cls)} bootloader manager was detected but could not be initialized: "
            f"{err}.{suffix}"
        ) from err

    def _initramfs_construct_err(cls: type, err: BaseException) -> None:
        if isinstance(err, PermissionError):
            raise err
        logger.error(
            "%s() constructor raised during firmware-backend selection: %s",
            cls.__name__, err,
        )
        extra = _format_skip_details(
            live_skip_reasons=live_skip_reasons,
            probe_errors=probe_errors,
            connector=connector,
        )
        suffix = f" {extra}" if extra else ""
        raise NoSupportedInitramfsError(
            f"The {_backend_label(cls)} initramfs manager was detected but could not be initialized: "
            f"{err}.{suffix}"
        ) from err

    bootloader = first_probing_backend(
        (cls for cls in _BOOTLOADER_BACKEND_CASCADE if not bootloader_name or cls.__name__ == bootloader_name),
        on_probe_error=_select_probe_err,
        on_construct_error=_bootloader_construct_err,
        propagate_permission_errors=True,
    )
    if bootloader is None:
        example = _manual_firmware_example(connector)
        extra = _format_skip_details(
            live_skip_reasons=live_skip_reasons,
            probe_errors=probe_errors,
            connector=connector,
        )
        detail = f" {extra}" if extra else ""
        raise NoSupportedBootloaderError(
            "No supported bootloader manager found on this system. "
            "The firmware install path requires one of: rpm-ostree, grubby, "
            "UKI (systemd-boot), systemd-boot (active), Limine, rEFInd, "
            "update-grub, or grub-mkconfig. "
            f"Manual setup: add {example} (omit the cardN- prefix before the colon) "
            f"to your kernel command line and embed the EDID file in your initramfs.{detail}"
        )

    probe_errors.clear()
    candidates = list(probing_backends(
        (cls for cls in _INITRAMFS_BACKEND_CASCADE if not initramfs_name or cls.__name__ == initramfs_name),
        on_probe_error=_select_probe_err,
        on_construct_error=_initramfs_construct_err,
        propagate_permission_errors=True,
    ))
    if not candidates:
        extra = _format_skip_details(
            live_skip_reasons=live_skip_reasons,
            probe_errors=probe_errors,
            connector=connector,
        )
        detail = f" {extra}" if extra else ""
        raise NoSupportedInitramfsError(
            "No supported initramfs manager found. "
            "Expected rpm-ostree, UKI, dracut, update-initramfs, mkinitcpio, or booster. "
            "Manual regeneration commands: dracut --force, update-initramfs -u, mkinitcpio -P, "
            f"or booster build.{detail}"
        )
    return bootloader, select_image_backend(bootloader, candidates)


def _call_firmware_backends(
    fn: object,
    *,
    live_skip_reasons: Sequence[str] | None = None,
    connector: str | None = None,
) -> tuple[BootloaderBackend, InitramfsBackend]:
    try:
        fw_params = inspect.signature(fn).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        fw_params = {}  # type: ignore[assignment]
    accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in fw_params.values())
    fw_kwargs: dict[str, object] = {}
    if live_skip_reasons is not None and ("live_skip_reasons" in fw_params or accepts_var_kw):
        fw_kwargs["live_skip_reasons"] = live_skip_reasons
    if connector is not None and ("connector" in fw_params or accepts_var_kw):
        fw_kwargs["connector"] = connector
    return fn(**fw_kwargs)  # type: ignore[operator,no-any-return]


def auto_select_method(
    connector: str | None = None,
) -> tuple[str, BootloaderBackend | None, InitramfsBackend | None, bool]:
    """Choose a method for a new install. Never use this to infer existing ownership."""
    from . import require_firmware_support

    available, skip_reasons = _probe_live_eligibility(connector, propagate_permission_errors=True)
    if available:
        return available[0], None, None, False

    bootloader, initramfs = _call_firmware_backends(
        firmware_backends,
        live_skip_reasons=skip_reasons,
        connector=connector,
    )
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


@dataclass(frozen=True)
class AdvisoryPreflight:
    """Result of a read-only preview that may degrade cleanly when debugfs is root-only."""

    method: str | None
    loader: BootloaderBackend | None
    image: InitramfsBackend | None
    recovery: bool
    access_limited: bool = False
    access_note: str = ""


def preflight_install_advisory(
    connector: str, method: str = "auto", *, grace: bool = False,
) -> AdvisoryPreflight:
    """Preview an installation method, returning access_limited instead of crashing on 0700 debugfs."""
    from .._naming import validate_connector

    validate_connector(connector)
    try:
        resolved, loader, image, recovery = preflight_install(connector, method, grace=grace)
        return AdvisoryPreflight(resolved, loader, image, recovery)
    except PermissionError:
        chosen = method if method in ("firmware", "systemd", "udev") else "auto"
        cmd = f"sudo edid-wizard persist {connector} your-edid.bin --method {chosen} --dry-run"
        return AdvisoryPreflight(
            None if chosen == "auto" else chosen,
            None,
            None,
            False,
            access_limited=True,
            access_note=(
                f"Cannot inspect protected installation or debugfs files for {connector} with current permissions. "
                f"Run {cmd} as administrator to complete the preview."
            ),
        )


def preflight_install(
    connector: str, method: str = "auto", *, grace: bool = False, prefer_existing: bool = True,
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
    from ._state import installed_method

    validate_connector(connector)
    if method == "auto" and prefer_existing:
        existing = installed_method(connector)
        if existing in ("firmware", "systemd", "udev"):
            method = existing
    if method == "auto":
        method, loader, image, recovery = auto_select_method(connector)
    elif method == "firmware":
        loader, image = _call_firmware_backends(firmware_backends, connector=connector)
        require_firmware_support(image)
        recovery = bool(loader.supports_recovery_entry)
    elif method in ("udev", "systemd"):
        require_debugfs_unlocked(detect_lockdown_mode(), method)
        try:
            writable = probe_debugfs_writable(_debugfs_path_for_connector(connector))
        except PermissionError as exc:
            raise PermissionError(
                f"Cannot inspect the debugfs override endpoint for {connector} with current permissions. "
                f"Run sudo edid-wizard persist {connector} your-edid.bin --method {method} --dry-run "
                "as administrator to verify this method."
            ) from exc
        if not writable:
            raise ValueError(
                f"No writable debugfs override endpoint is available for {connector}. "
                "Check whether the display driver exposes debugfs overrides or run "
                f"sudo edid-wizard persist-status {connector}."
            )
        tool = ["udevadm", "version"] if method == "udev" else ["systemctl", "--version"]
        if _run(tool).returncode:
            raise ValueError(f"{method} cannot be installed because {tool[0]} is unavailable on this host")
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
    roots: Paths | None = None, allow_experimental: bool = False,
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
        if allow_experimental:
            record, previous, _, _ = prepare_record(
                connector, data, method, roots, grace=grace, oneshot=oneshot, expected_original=expected_original,
                allow_experimental=True,
            )
        else:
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
