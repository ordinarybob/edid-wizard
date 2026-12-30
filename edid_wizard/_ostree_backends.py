"""Atomic rpm-ostree bootloader and initramfs backends for OSTree Linux hosts."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shlex
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

from . import _initramfs_backends as _ib
from . import _subprocess as _subproc
from ._boot_files import BootRollbackError, Reversible
from ._bootloader_backends import (
    _ARG,
    _EDID,
    _EDID_ALIAS,
    _GRUBENV_PATH,
    _WIZARD_MAPPING,
    BootTarget,
    _check_firmware_options,
    _check_init_edid,
    _check_selectors,
    _effective_mappings,
    _firmware_peer_paths,
    _grubenv_menu_auto_hide,
    _is_permission_error_text,
    _mappings,
    _sync_grubenv_menu,
    kernel_arg_present,
)
from ._errors import BootloaderInvocationError, InitramfsRegenerateError
from ._logging import get_logger
from ._platform_contract import OSTREE_FIRMWARE_DIR, OSTREE_MARKER_PATH
from .layout import MAX_EDID

logger = get_logger(__name__)

_SUBPROCESS_TIMEOUT: float = 30.0
_INITRAMFS_TIMEOUT: float = 300.0
_LIB_FIRMWARE_EDID_DIR = "/lib/firmware/edid"
_DROPIN_PREFIX = "90-edid-wizard-"
_DROPIN_SUFFIX = ".conf"
_INITRAMFS_OWNER_MARKER = ".edid-wizard-initramfs-state"
_OWNER_ENABLED_BY_WIZARD = "enabled-by-edid-wizard"
_OWNER_PRE_EXISTING = "pre-existing"
_EDID_MAPPING_RE = re.compile(r"\A[A-Za-z0-9_.-]+:edid/[A-Za-z0-9._-]+\.bin\Z", re.ASCII)
_SAFE_FILENAME_RE = re.compile(r"\A[A-Za-z0-9._-]+\.bin\Z", re.ASCII)


def _run(cmd: list[str], *, timeout: float = _SUBPROCESS_TIMEOUT) -> subprocess.CompletedProcess[bytes]:
    """Run an rpm-ostree subprocess with timeout enforcement."""
    return _subproc.run(cmd, timeout=timeout)


def _run_boot(cmd: list[str], context: str, *, timeout: float = _SUBPROCESS_TIMEOUT) -> bytes:
    try:
        result = _run(cmd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise BootloaderInvocationError(f"{context}: timed out after {timeout}s") from exc
    except PermissionError:
        raise
    except OSError as exc:
        raise BootloaderInvocationError(f"{context}: cannot run {cmd[0]}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _is_permission_error_text(stderr):
            raise PermissionError(f"{context}: permission denied: {' '.join(cmd)}: {stderr}")
        raise BootloaderInvocationError(f"{context}: exit {result.returncode}: {stderr}")
    return result.stdout


def _run_initramfs(cmd: list[str], context: str, *, timeout: float = _INITRAMFS_TIMEOUT) -> bytes:
    try:
        result = _run(cmd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise InitramfsRegenerateError(f"{context}: timed out after {timeout}s") from exc
    except PermissionError:
        raise
    except OSError as exc:
        raise InitramfsRegenerateError(f"{context}: cannot run {cmd[0]}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _is_permission_error_text(stderr):
            raise PermissionError(f"{context}: permission denied: {' '.join(cmd)}: {stderr}")
        raise InitramfsRegenerateError(f"{context}: exit {result.returncode}: {stderr}")
    return result.stdout


def _host_kernel_release() -> str:
    uname_fn = getattr(os, "uname", None)
    if uname_fn is not None:
        release = str(uname_fn().release)
        if release:
            return release
    return platform.release() or "unknown"


def _pre_init_tokens(tokens: list[str]) -> list[str]:
    try:
        sep = tokens.index("--")
    except ValueError:
        return tokens
    return tokens[:sep]


def _tokens_as_rows(tokens: list[str]) -> list[str]:
    """Convert shlex-parsed kargs tokens into single-word rows for shared cmdline helpers."""
    rows: list[str] = []
    for token in tokens:
        if any(ch.isspace() for ch in token) and '"' not in token:
            rows.append(f'"{token}"')
        else:
            rows.append(token)
    return rows


def _booted_deployment(status: dict[str, Any]) -> dict[str, Any] | None:
    deployments = status.get("deployments")
    if not isinstance(deployments, list):
        return None
    for deployment in deployments:
        if isinstance(deployment, dict) and deployment.get("booted") is True:
            return deployment
    return None


def _target_initramfs_deployment(status: dict[str, Any]) -> dict[str, Any] | None:
    """Return the pending/staged deployment if present, otherwise the booted deployment."""
    deployments = status.get("deployments")
    if not isinstance(deployments, list):
        return None
    for dep in deployments:
        if isinstance(dep, dict) and dep.get("staged") is True:
            return dep
    booted_index = next(
        (i for i, dep in enumerate(deployments) if isinstance(dep, dict) and dep.get("booted") is True),
        None,
    )
    if booted_index is None:
        return None
    if booted_index > 0:
        pending = deployments[0]
        if isinstance(pending, dict):
            return pending
    booted = deployments[booted_index]
    return booted if isinstance(booted, dict) else None


def _deployment_initramfs_enabled(deployment: dict[str, Any]) -> bool:
    return bool(deployment.get("initramfs-enabled") or deployment.get("regenerate-initramfs"))


def _deployment_initramfs_args(deployment: dict[str, Any]) -> list[str]:
    raw_args = deployment.get("initramfs-args")
    if not isinstance(raw_args, list):
        return []
    return [item.removeprefix("--arg=") for item in raw_args if isinstance(item, str)]


def _deployment_has_include(deployment: dict[str, Any], staged_path: str, target_path: str) -> bool:
    normalized = _deployment_initramfs_args(deployment)
    return any(
        normalized[i] in ("--include", "-I")
        and normalized[i + 1] == staged_path
        and normalized[i + 2] == target_path
        for i in range(max(0, len(normalized) - 2))
    )


def _check_no_conflicting_mapping(rows: list[str], requested: list[str]) -> None:
    selectors = {v.split(":", 1)[0] for v in requested if ":" in v}
    for item in _effective_mappings(rows):
        if item.split(":", 1)[0] in selectors and item not in requested:
            raise BootloaderInvocationError(f"Conflicting existing mapping {item}")


def _validate_edid_arg(arg: str) -> list[str]:
    """Validate canonical ``drm.edid_firmware=<conn>:edid/<file>.bin`` kernel argument."""
    if not isinstance(arg, str) or not arg.startswith(_EDID) or not _ARG.fullmatch(arg):
        raise BootloaderInvocationError(
            f"Unsupported rpm-ostree EDID kernel argument: {arg!r}; "
            "expected drm.edid_firmware=<connector>:edid/<file>.bin"
        )
    requested = _mappings(arg)
    if not requested:
        raise BootloaderInvocationError(
            f"Empty rpm-ostree EDID kernel argument: {arg!r}; "
            "expected drm.edid_firmware=<connector>:edid/<file>.bin"
        )
    for item in requested:
        if not _EDID_MAPPING_RE.fullmatch(item) or ".." in item:
            raise BootloaderInvocationError(
                f"Invalid EDID connector mapping in {arg!r}: {item!r}; "
                "expected <connector>:edid/<file>.bin"
            )
    _check_selectors(requested)
    return requested


class RpmOstreeBootBackend(Reversible):
    """Atomic bootloader adapter using ``rpm-ostree kargs`` on OSTree deployments."""

    supports_recovery_entry: bool = True

    def __init__(
        self,
        ostree_marker: str = OSTREE_MARKER_PATH,
        rpm_ostree_bin: str = "rpm-ostree",
        grubenv_path: str | None = None,
        editenv_bin: str | None = None,
    ) -> None:
        self.ostree_marker = ostree_marker
        self.rpm_ostree_bin = rpm_ostree_bin
        self._grubenv_override = grubenv_path
        self._editenv_bin = editenv_bin
        self._in_transaction = False

    def _resolved_grubenv_path(self) -> Path | None:
        if self._grubenv_override is not None:
            return Path(self._grubenv_override)
        return Path(_GRUBENV_PATH) if self.ostree_marker == OSTREE_MARKER_PATH else None

    @classmethod
    def probe(cls) -> bool:
        return Path(OSTREE_MARKER_PATH).exists() and _subproc.find_executable("rpm-ostree") is not None

    def _kargs_tokens(self) -> list[str]:
        raw = _run_boot([self.rpm_ostree_bin, "kargs"], "Read rpm-ostree kargs")
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return []
        try:
            return shlex.split(text)
        except ValueError as exc:
            raise BootloaderInvocationError(f"Unclosed quote in rpm-ostree kargs: {exc}") from exc

    def _status_json(self) -> dict[str, Any]:
        raw = _run_boot([self.rpm_ostree_bin, "status", "--json"], "Read rpm-ostree status")
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise BootloaderInvocationError(f"Invalid JSON from rpm-ostree status --json: {exc}") from exc
        if not isinstance(parsed, dict):
            raise BootloaderInvocationError("Expected JSON object from rpm-ostree status --json")
        return parsed

    def _require_booted_deployment(self) -> dict[str, Any]:
        deployment = _booted_deployment(self._status_json())
        if deployment is None:
            raise BootloaderInvocationError("No booted deployment reported by rpm-ostree status --json")
        return deployment

    def _check_tokens_for_edit(self, tokens: list[str], *, check_firmware_path: bool) -> list[str]:
        aliases = [tok for tok in tokens if tok.startswith(_EDID_ALIAS)]
        if aliases:
            raise BootloaderInvocationError(
                f"Conflicting drm.edid-firmware= argument(s) found in rpm-ostree kargs ({', '.join(aliases)}). "
                "Remove or convert to drm.edid_firmware= before proceeding."
            )
        rows = _tokens_as_rows(tokens)
        if check_firmware_path:
            _check_firmware_options(rows)
            if "--" in tokens:
                raise BootloaderInvocationError(
                    "Existing rpm-ostree kernel arguments contain '--'; rpm-ostree kargs --append-if-missing "
                    "would append after '--'. Remove or relocate '--' before installing firmware."
                )
        else:
            _check_init_edid(rows)
        edid_tokens = [tok for tok in _pre_init_tokens(tokens) if tok.startswith(_EDID)]
        if len(edid_tokens) > 1:
            raise BootloaderInvocationError(
                f"Multiple drm.edid_firmware= arguments found in rpm-ostree kargs ({', '.join(edid_tokens)}). "
                "Consolidate them into a single argument before proceeding."
            )
        return edid_tokens

    def _revert_edid_tokens(self, pre_edid: list[str]) -> None:
        cur_edid = [tok for tok in self._kargs_tokens() if tok.startswith(_EDID)]
        if cur_edid == pre_edid:
            return
        flags: list[str]
        if not pre_edid:
            flags = [f"--delete-if-present={tok}" for tok in cur_edid]
        elif len(pre_edid) == 1 and not cur_edid:
            flags = [f"--append-if-missing={pre_edid[0]}"]
        elif len(pre_edid) == 1 and len(cur_edid) == 1:
            cur_val = cur_edid[0][len(_EDID) :]
            pre_val = pre_edid[0][len(_EDID) :]
            if cur_val and pre_val:
                flags = [f"--replace={_EDID}{cur_val}={pre_val}"]
            elif not cur_val:
                flags = [f"--replace={_EDID}{pre_val}"]
            else:
                flags = [f"--delete-if-present={cur_edid[0]}", f"--append-if-missing={pre_edid[0]}"]
        else:
            flags = [
                *(f"--delete-if-present={tok}" for tok in cur_edid if tok not in pre_edid),
                *(f"--append-if-missing={tok}" for tok in pre_edid if tok not in cur_edid),
            ]
        if not flags:
            return
        _run_boot(
            [self.rpm_ostree_bin, "kargs", *flags],
            "Revert rpm-ostree kargs",
            timeout=_INITRAMFS_TIMEOUT,
        )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._in_transaction:
            yield
            return
        pre_edid = [tok for tok in self._kargs_tokens() if tok.startswith(_EDID)]
        self._in_transaction = True
        try:
            with self._changes():
                yield
        except BaseException as exc:
            try:
                self._revert_edid_tokens(pre_edid)
            except BaseException as revert_exc:
                raise BootRollbackError(
                    f"{exc}. Could not restore rpm-ostree kargs: {revert_exc}"
                ) from exc
            raise
        finally:
            self._in_transaction = False

    def _plan_add(self, arg: str) -> tuple[str | None, list[str]]:
        requested = _validate_edid_arg(arg)
        tokens = self._kargs_tokens()
        edid_tokens = self._check_tokens_for_edit(tokens, check_firmware_path=True)
        if not edid_tokens:
            return None, requested
        old_token = edid_tokens[0]
        current = _mappings(old_token)
        if any(v and not _ARG.fullmatch(_EDID + v) for v in current):
            raise BootloaderInvocationError("Unsupported existing EDID mapping in rpm-ostree kargs")
        _check_no_conflicting_mapping(_tokens_as_rows(tokens), requested)
        merged = list(current)
        merged.extend(v for v in requested if v not in merged)
        _check_selectors(current)
        _check_selectors(merged)
        _firmware_peer_paths(merged, requested)
        return old_token, merged

    def preflight(self, arg: str) -> None:
        self._plan_add(arg)
        self._require_booted_deployment()

    def add_kernel_arg(self, arg: str) -> None:
        old_token, merged = self._plan_add(arg)
        new_val = ",".join(merged)
        if old_token is None:
            _run_boot(
                [self.rpm_ostree_bin, "kargs", f"--append-if-missing={_EDID}{new_val}"],
                "Append rpm-ostree EDID karg",
                timeout=_INITRAMFS_TIMEOUT,
            )
            return

        old_val = old_token[len(_EDID) :]
        if new_val == old_val:
            return
        replace_spec = f"--replace={_EDID}{old_val}={new_val}" if old_val else f"--replace={_EDID}{new_val}"
        _run_boot(
            [self.rpm_ostree_bin, "kargs", replace_spec],
            "Update rpm-ostree EDID karg",
            timeout=_INITRAMFS_TIMEOUT,
        )

    def remove_kernel_arg(self, arg: str) -> None:
        requested = _validate_edid_arg(arg)
        tokens = self._kargs_tokens()
        edid_tokens = self._check_tokens_for_edit(tokens, check_firmware_path=False)
        if not edid_tokens:
            return

        old_token = edid_tokens[0]
        old_val = old_token[len(_EDID) :]
        current = _mappings(old_token)
        remaining = [v for v in current if v not in requested]
        if remaining == current:
            return
        _check_selectors(current)
        _check_selectors(remaining)
        if remaining:
            new_val = ",".join(remaining)
            _run_boot(
                [self.rpm_ostree_bin, "kargs", f"--replace={_EDID}{old_val}={new_val}"],
                "Update rpm-ostree EDID karg",
                timeout=_INITRAMFS_TIMEOUT,
            )
        else:
            _run_boot(
                [self.rpm_ostree_bin, "kargs", f"--delete-if-present={old_token}"],
                "Remove rpm-ostree EDID karg",
                timeout=_INITRAMFS_TIMEOUT,
            )

    def has_kernel_arg(self, arg: str) -> bool | None:
        try:
            tokens = self._kargs_tokens()
            if any(tok.startswith(_EDID_ALIAS) for tok in tokens):
                return None
            rows = _tokens_as_rows(tokens)
            _check_init_edid(rows)
            return kernel_arg_present(" ".join(rows), arg)
        except (BootloaderInvocationError, OSError, ValueError):
            return None

    def current_mappings(self) -> tuple[str, ...]:
        """Return effective ordered ``drm.edid_firmware`` connector mappings from kargs."""
        tokens = self._kargs_tokens()
        if any(tok.startswith(_EDID_ALIAS) for tok in tokens):
            raise BootloaderInvocationError("Conflicting drm.edid-firmware= argument in rpm-ostree kargs")
        rows = _tokens_as_rows(tokens)
        _check_init_edid(rows)
        return tuple(_effective_mappings(rows))

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        del kernel_arg_to_strip
        self._require_booted_deployment()
        grubenv = self._resolved_grubenv_path()
        if grubenv is not None:
            with self._changes() as files:
                _sync_grubenv_menu(
                    files,
                    active=True,
                    grubenv_path=grubenv,
                    editenv_bin=self._editenv_bin,
                )

    def remove_recovery_entry(self) -> None:
        self._require_booted_deployment()
        grubenv = self._resolved_grubenv_path()
        if grubenv is not None:
            still_managed = any(_WIZARD_MAPPING.fullmatch(m) for m in self.current_mappings())
            with self._changes() as files:
                _sync_grubenv_menu(
                    files,
                    active=still_managed,
                    grubenv_path=grubenv,
                    editenv_bin=self._editenv_bin,
                )

    def has_recovery_entry(self) -> bool:
        try:
            if _booted_deployment(self._status_json()) is None:
                return False
            grubenv = self._resolved_grubenv_path()
            if grubenv is not None:
                hidden = _grubenv_menu_auto_hide(grubenv, editenv_bin=self._editenv_bin)
                if hidden in {"1", "2"}:
                    return False
            return True
        except (BootloaderInvocationError, OSError, ValueError):
            return False

    def boot_targets(self) -> tuple[BootTarget, ...]:
        release = ""
        try:
            deployment = _booted_deployment(self._status_json())
            if deployment is not None:
                kv = deployment.get("kernel-version")
                if isinstance(kv, str) and kv.strip():
                    release = kv.strip()
        except (BootloaderInvocationError, OSError, ValueError):
            release = ""
        if not release:
            release = _host_kernel_release()
        modules_dir = Path("/usr/lib/modules") / release
        return (BootTarget(modules_dir / "vmlinuz", modules_dir / "initramfs.img", ()),)

    def initrd_paths(self) -> tuple[Path, ...]:
        return ()


class RpmOstreeInitramfsBackend(Reversible):
    """Atomic initramfs adapter using ``rpm-ostree initramfs`` and dracut drop-ins."""

    def __init__(
        self,
        ostree_marker: str = OSTREE_MARKER_PATH,
        rpm_ostree_bin: str = "rpm-ostree",
        firmware_staging_dir: str = OSTREE_FIRMWARE_DIR,
        dracut_conf_dir: str = "/etc/dracut.conf.d",
        boot_ostree_dir: str = "/boot/ostree",
    ) -> None:
        self.ostree_marker = ostree_marker
        self.rpm_ostree_bin = rpm_ostree_bin
        self.firmware_staging_dir = firmware_staging_dir
        self.dracut_conf_dir = dracut_conf_dir
        self._boot_ostree_dir = Path(boot_ostree_dir)
        self._staging_dir_posix = PurePosixPath(Path(firmware_staging_dir).as_posix()).as_posix().rstrip("/")
        self._in_transaction = False
        self._tx_prior_initramfs: tuple[bool, list[str]] | None = None
        self._tx_regenerated = False

    @classmethod
    def probe(cls) -> bool:
        return Path(OSTREE_MARKER_PATH).exists() and _subproc.find_executable("rpm-ostree") is not None

    def _validate_firmware_path(self, path: str) -> str:
        """Validate ``path`` and return its safe ``<name>.bin`` basename."""
        if not isinstance(path, str):
            raise ValueError(f"firmware path must be str, got {type(path).__name__}")
        if any(ch in path for ch in ("\0", "\n", "\r", "\\", '"', "'")) or any(ch.isspace() for ch in path):
            raise ValueError(f"Unsafe firmware path for initramfs config: {path!r}")

        filename: str | None = None
        if path.startswith(f"{_LIB_FIRMWARE_EDID_DIR}/"):
            _ib._assert_safe_firmware_path(path)
            filename = path.removeprefix(f"{_LIB_FIRMWARE_EDID_DIR}/")
        elif path.startswith(f"{OSTREE_FIRMWARE_DIR}/"):
            candidate = path.removeprefix(f"{OSTREE_FIRMWARE_DIR}/")
            _ib._assert_safe_firmware_path(f"{_LIB_FIRMWARE_EDID_DIR}/{candidate}")
            filename = candidate
        elif self._staging_dir_posix and path.startswith(f"{self._staging_dir_posix}/"):
            candidate = path.removeprefix(f"{self._staging_dir_posix}/")
            if "/" not in candidate:
                _ib._assert_safe_firmware_path(f"{_LIB_FIRMWARE_EDID_DIR}/{candidate}")
                filename = candidate

        if filename is None or not _SAFE_FILENAME_RE.fullmatch(filename) or ".." in filename:
            raise ValueError(f"Unsafe firmware path for initramfs config: {path!r}")
        return filename

    def _staged_path_str(self, filename: str) -> str:
        return f"{self._staging_dir_posix}/{filename}"

    def _staged_path(self, filename: str) -> Path:
        return Path(self.firmware_staging_dir) / filename

    def _drop_in_path(self, path: str) -> Path:
        filename = self._validate_firmware_path(path)
        stem = filename.removesuffix(".bin")
        return Path(self.dracut_conf_dir) / f"{_DROPIN_PREFIX}{stem}{_DROPIN_SUFFIX}"

    def _drop_in_body(self, filename: str) -> str:
        return f'install_items+=" {self._staged_path_str(filename)} "\n'

    def _registered_includes(self) -> list[tuple[str, str]]:
        conf_dir = Path(self.dracut_conf_dir)
        if not conf_dir.is_dir():
            return []
        includes: list[tuple[str, str]] = []
        for entry in sorted(conf_dir.glob(f"{_DROPIN_PREFIX}*{_DROPIN_SUFFIX}")):
            if entry.is_symlink():
                raise InitramfsRegenerateError(f"Refusing to read symlink dracut drop-in {entry}")
            stem = entry.name.removeprefix(_DROPIN_PREFIX).removesuffix(_DROPIN_SUFFIX)
            filename = f"{stem}.bin"
            if not _SAFE_FILENAME_RE.fullmatch(filename) or ".." in filename:
                raise InitramfsRegenerateError(f"Unrecognized dracut drop-in name {entry}")
            expected_body = self._drop_in_body(filename)
            try:
                actual_body = entry.read_bytes().decode("utf-8")
            except (OSError, UnicodeError) as exc:
                raise InitramfsRegenerateError(f"Cannot read dracut drop-in {entry}: {exc}") from exc
            if actual_body != expected_body:
                raise InitramfsRegenerateError(
                    f"Unrecognized content in dracut drop-in {entry}: "
                    f"expected {expected_body!r}, got {actual_body!r}"
                )
            includes.append((self._staged_path_str(filename), f"{_LIB_FIRMWARE_EDID_DIR}/{filename}"))
        return includes

    def _owner_marker_path(self) -> Path:
        return Path(self.dracut_conf_dir) / _INITRAMFS_OWNER_MARKER

    def _read_owner_marker(self) -> str | None:
        marker = self._owner_marker_path()
        if marker.is_symlink():
            raise InitramfsRegenerateError(f"Refusing to read symlink initramfs ownership marker {marker}")
        try:
            return marker.read_bytes().decode("utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            raise InitramfsRegenerateError(f"Cannot read initramfs ownership marker {marker}: {exc}") from exc

    def _has_foreign_dracut_conf(self) -> bool:
        conf_dir = Path(self.dracut_conf_dir)
        try:
            with os.scandir(conf_dir) as it:
                return any(
                    entry.name.endswith(_DROPIN_SUFFIX) and not entry.name.startswith(_DROPIN_PREFIX)
                    for entry in it
                )
        except FileNotFoundError:
            return False

    def _should_disable_initramfs(self, *, enabled: bool, existing_args: list[str], user_args: list[str]) -> bool:
        if not enabled:
            return True
        if self._has_foreign_dracut_conf():
            return False
        marker_state = self._read_owner_marker()
        if marker_state == _OWNER_PRE_EXISTING:
            return False
        if marker_state == _OWNER_ENABLED_BY_WIZARD:
            return True
        return len(existing_args) != len(user_args)

    def _deployment_initramfs_path(self, deployment: dict[str, Any]) -> tuple[Path | None, str]:
        osname = deployment.get("osname")
        bootcsum = deployment.get("bootcsum")
        kver = deployment.get("kernel-version")
        if not (isinstance(osname, str) and osname and isinstance(bootcsum, str) and bootcsum):
            return None, ""
        release = kver.strip() if isinstance(kver, str) and kver.strip() else _host_kernel_release()
        dep_dir = self._boot_ostree_dir / f"{osname}-{bootcsum}"
        if not dep_dir.is_dir():
            return None, release
        return dep_dir / f"initramfs-{release}.img", release

    def _status_json(self) -> dict[str, Any]:
        raw = _run_initramfs(
            [self.rpm_ostree_bin, "status", "--json"],
            "Read rpm-ostree status",
            timeout=_SUBPROCESS_TIMEOUT,
        )
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise InitramfsRegenerateError(f"Invalid JSON from rpm-ostree status --json: {exc}") from exc
        if not isinstance(parsed, dict):
            raise InitramfsRegenerateError("Expected JSON object from rpm-ostree status --json")
        return parsed

    def _read_initramfs_state(self) -> tuple[bool, list[str]]:
        """Return ``(initramfs_enabled, initramfs_args)`` for the target OSTree deployment."""
        target = _target_initramfs_deployment(self._status_json())
        if target is None:
            raise InitramfsRegenerateError("No target deployment reported by rpm-ostree status --json")
        return _deployment_initramfs_enabled(target), _deployment_initramfs_args(target)

    def _is_managed_include_pair(self, staged: str, target: str) -> bool:
        if not target.startswith(f"{_LIB_FIRMWARE_EDID_DIR}/"):
            return False
        prefixes = [f"{OSTREE_FIRMWARE_DIR}/"]
        if self._staging_dir_posix:
            staging_prefix = f"{self._staging_dir_posix}/"
            if staging_prefix not in prefixes:
                prefixes.append(staging_prefix)
        return any(staged.startswith(prefix) for prefix in prefixes)

    def _strip_managed_includes(self, args: list[str]) -> list[str]:
        """Strip EDID Wizard ``--include`` / ``-I`` triples while preserving all user args."""
        kept: list[str] = []
        i = 0
        total = len(args)
        while i < total:
            if (
                i + 2 < total
                and args[i] in ("--include", "-I")
                and self._is_managed_include_pair(args[i + 1], args[i + 2])
            ):
                i += 3
                continue
            kept.append(args[i])
            i += 1
        return kept

    def _restore_initramfs_state(self, prior_enabled: bool, prior_args: list[str]) -> None:
        cmd = (
            [self.rpm_ostree_bin, "initramfs", "--enable", *(f"--arg={arg}" for arg in prior_args)]
            if prior_enabled
            else [self.rpm_ostree_bin, "initramfs", "--disable"]
        )
        _run_initramfs(cmd, "Restore rpm-ostree initramfs")

    @contextmanager
    def transaction(self, path: str) -> Iterator[None]:
        drop_in = self._drop_in_path(path)
        if drop_in.is_symlink():
            raise InitramfsRegenerateError(f"Refusing to manage symlink dracut drop-in {drop_in}")
        if self._in_transaction:
            with self._changes() as files:
                try:
                    files.remember(drop_in)
                except OSError as exc:
                    raise InitramfsRegenerateError(f"Cannot snapshot dracut drop-in {drop_in}: {exc}") from exc
                yield
            return

        prior_initramfs: tuple[bool, list[str]] | None
        try:
            prior_initramfs = self._read_initramfs_state()
        except (InitramfsRegenerateError, OSError, ValueError):
            prior_initramfs = None

        self._in_transaction = True
        self._tx_prior_initramfs = prior_initramfs
        self._tx_regenerated = False
        try:
            with self._changes() as files:
                try:
                    files.remember(drop_in)
                except OSError as exc:
                    raise InitramfsRegenerateError(f"Cannot snapshot dracut drop-in {drop_in}: {exc}") from exc
                yield
        except BaseException as exc:
            if self._tx_regenerated:
                if self._tx_prior_initramfs is None:
                    raise BootRollbackError(
                        f"{exc}. Could not restore rpm-ostree initramfs: prior state unavailable"
                    ) from exc
                prior_enabled, prior_args = self._tx_prior_initramfs
                try:
                    self._restore_initramfs_state(prior_enabled, prior_args)
                except BaseException as revert_exc:
                    raise BootRollbackError(
                        f"{exc}. Could not restore rpm-ostree initramfs: {revert_exc}"
                    ) from exc
            raise
        finally:
            self._in_transaction = False
            self._tx_prior_initramfs = None
            self._tx_regenerated = False

    def register_firmware_file(self, path: str) -> None:
        filename = self._validate_firmware_path(path)
        drop_in = self._drop_in_path(path)
        body = self._drop_in_body(filename)
        if drop_in.is_symlink():
            raise InitramfsRegenerateError(f"Refusing to overwrite symlink dracut drop-in {drop_in}")
        if drop_in.exists():
            try:
                existing = drop_in.read_bytes().decode("utf-8")
            except (OSError, UnicodeError) as exc:
                raise InitramfsRegenerateError(f"Cannot read existing dracut drop-in {drop_in}: {exc}") from exc
            if existing != body:
                raise InitramfsRegenerateError(f"Refusing to overwrite unrecognized dracut drop-in {drop_in}")
        with self._changes() as files:
            try:
                files.write(drop_in, body)
            except OSError as exc:
                raise InitramfsRegenerateError(f"Cannot write dracut drop-in {drop_in}: {exc}") from exc

    def unregister_firmware_file(self, path: str) -> None:
        filename = self._validate_firmware_path(path)
        drop_in = self._drop_in_path(path)
        body = self._drop_in_body(filename)
        if drop_in.is_symlink():
            raise InitramfsRegenerateError(f"Refusing to delete symlink dracut drop-in {drop_in}")
        if not drop_in.exists():
            return
        try:
            existing = drop_in.read_bytes().decode("utf-8")
        except (OSError, UnicodeError) as exc:
            raise InitramfsRegenerateError(f"Cannot read existing dracut drop-in {drop_in}: {exc}") from exc
        if existing != body:
            raise InitramfsRegenerateError(f"Refusing to delete unrecognized dracut drop-in {drop_in}")
        with self._changes() as files:
            try:
                files.remove(drop_in)
            except OSError as exc:
                raise InitramfsRegenerateError(f"Cannot remove dracut drop-in {drop_in}: {exc}") from exc

    def is_firmware_file_registered(self, path: str) -> bool:
        filename = self._validate_firmware_path(path)
        drop_in = self._drop_in_path(path)
        body = self._drop_in_body(filename)
        if drop_in.is_symlink():
            return False
        try:
            return drop_in.read_bytes().decode("utf-8") == body
        except (OSError, UnicodeError):
            return False

    def target_kernel_releases(self) -> tuple[str, ...]:
        return (_host_kernel_release(),)

    def regenerate(self) -> None:
        includes = self._registered_includes()
        if self._in_transaction and self._tx_prior_initramfs is not None and not self._tx_regenerated:
            enabled, existing_args = self._tx_prior_initramfs
        else:
            enabled, existing_args = self._read_initramfs_state()
            if self._in_transaction and self._tx_prior_initramfs is None:
                self._tx_prior_initramfs = (enabled, list(existing_args))
        user_args = self._strip_managed_includes(existing_args)
        marker = self._owner_marker_path()
        marker_state = self._read_owner_marker()
        with self._changes() as files:
            if not includes and not user_args:
                if self._should_disable_initramfs(
                    enabled=enabled,
                    existing_args=existing_args,
                    user_args=user_args,
                ):
                    cmd = [self.rpm_ostree_bin, "initramfs", "--disable"]
                else:
                    logger.warning(
                        "Keeping rpm-ostree initramfs regeneration enabled after removing the last EDID "
                        "drop-in because initramfs regeneration was pre-existing or other %s/*.conf "
                        "drop-ins exist.",
                        self.dracut_conf_dir,
                    )
                    cmd = [self.rpm_ostree_bin, "initramfs", "--enable"]
                if marker_state is not None:
                    files.remove(marker)
            else:
                if includes and marker_state is None:
                    if not enabled:
                        files.write(marker, f"{_OWNER_ENABLED_BY_WIZARD}\n")
                    elif len(existing_args) == len(user_args):
                        files.write(marker, f"{_OWNER_PRE_EXISTING}\n")
                elif not includes and marker_state is not None:
                    files.remove(marker)
                combined_args = list(user_args)
                for staged_path, target_path in includes:
                    combined_args.extend(["--include", staged_path, target_path])
                cmd = [self.rpm_ostree_bin, "initramfs", "--enable", *(f"--arg={arg}" for arg in combined_args)]
            _run_initramfs(cmd, "rpm-ostree initramfs regenerate")
            if self._in_transaction:
                self._tx_regenerated = True

    def verify_firmware_file(
        self,
        path: str,
        *,
        expected_bytes: bytes | None = None,
        expected_sha256: str | None = None,
    ) -> bool | None:
        filename = self._validate_firmware_path(path)
        try:
            parsed = self._status_json()
        except (InitramfsRegenerateError, OSError, ValueError):
            return None
        target = _target_initramfs_deployment(parsed)
        if target is None:
            return None
        target_path = f"{_LIB_FIRMWARE_EDID_DIR}/{filename}"
        in_deployment = _deployment_initramfs_enabled(target) and _deployment_has_include(
            target,
            self._staged_path_str(filename),
            target_path,
        )
        if not in_deployment:
            return False
        if not self.is_firmware_file_registered(path):
            return None
        staged_file = self._staged_path(filename)
        try:
            st = staged_file.lstat()
            if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= MAX_EDID:
                return None
            with staged_file.open("rb") as fh:
                staged_bytes = fh.read(MAX_EDID + 1)
        except OSError:
            return None
        if len(staged_bytes) != st.st_size or not 0 < len(staged_bytes) <= MAX_EDID:
            return None
        if expected_bytes is not None and staged_bytes != expected_bytes:
            return None
        if expected_sha256 is not None and hashlib.sha256(staged_bytes).hexdigest() != expected_sha256.lower():
            return None
        source_path = Path(path)
        if source_path != staged_file and source_path.is_file():
            try:
                if source_path.read_bytes() != staged_bytes:
                    return None
            except OSError:
                return None
        initrd_path, release = self._deployment_initramfs_path(target)
        if initrd_path is not None:
            if not initrd_path.is_file():
                return False
            try:
                actual = _ib._image_members(initrd_path, {target_path}.__contains__, release or "0")
                managed = actual.canonical.get(target_path)
                if managed is None:
                    return False
                if actual.selected(target_path, canonical_first=False) != managed:
                    return None
                if managed != staged_bytes:
                    return None
            except _ib._INSPECTION_ERRORS as exc:
                logger.warning("Cannot verify %s in OSTree initramfs %s: %s", target_path, initrd_path, exc)
                return None
        return True


__all__ = [
    "RpmOstreeBootBackend",
    "RpmOstreeInitramfsBackend",
]
