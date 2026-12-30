"""Frozen platform, immutable-host, extra-bootloader, and Secure Boot UKI contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

HostKind = Literal["standard", "rpm-ostree", "steamos", "immutable-other"]

SECURE_BOOT_GUID = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
EFIVAR_ATTR_PREFIX_LEN = 4

STEAMOS_INSTALL_PREFIX = "/var/opt/edid-wizard"
OSTREE_FIRMWARE_DIR = "/etc/edid-wizard/firmware"
OSTREE_MARKER_PATH = "/run/ostree-booted"

LIMINE_CONF_CANDIDATES: tuple[str, ...] = (
    "/boot/limine.conf",
    "/boot/limine/limine.conf",
    "/boot/efi/limine.conf",
    "/boot/efi/limine/limine.conf",
    "/efi/limine.conf",
    "/efi/limine/limine.conf",
)
REFIND_LINUX_CONF_PATH = "/boot/refind_linux.conf"
REFIND_CONF_CANDIDATES: tuple[str, ...] = (
    "/boot/efi/EFI/refind/refind.conf",
    "/efi/EFI/refind/refind.conf",
    "/boot/EFI/refind/refind.conf",
)
UKI_RECOVERY_SUFFIX = "-edid-recovery.efi"
UKI_CMDLINE_DROPIN_NAME = "90-edid-wizard.conf"


@dataclass(frozen=True)
class HostEnvironment:
    """Detected Linux filesystem immutability and handheld/atomic host profile."""

    kind: HostKind
    ostree_booted: bool
    steamos: bool
    usr_readonly: bool
    firmware_dir_readonly: bool
    recommended_install_prefix: str
    firmware_supported: bool
    firmware_refusal_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "ostree_booted": self.ostree_booted,
            "steamos": self.steamos,
            "usr_readonly": self.usr_readonly,
            "firmware_dir_readonly": self.firmware_dir_readonly,
            "recommended_install_prefix": self.recommended_install_prefix,
            "firmware_supported": self.firmware_supported,
            "firmware_refusal_reason": self.firmware_refusal_reason,
        }


@dataclass(frozen=True)
class SecureBootState:
    """UEFI Secure Boot and UKI signing capability assessment."""

    enabled: bool | None
    uki_signer: str | None
    can_rebuild_uki: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "uki_signer": self.uki_signer,
            "can_rebuild_uki": self.can_rebuild_uki,
            "reason": self.reason,
        }
