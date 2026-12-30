"""Tests for pure-Python PE/COFF UKI inspection, UkiBootBackend, and UkiInitramfsBackend."""

from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as bb
from edid_wizard import _extra_bootloaders as extra_bl
from edid_wizard import _initramfs_backends as ib
from edid_wizard import _ostree_backends as ostree
from edid_wizard import _subprocess as subproc
from edid_wizard import _uki_backends as uki
from edid_wizard._errors import (
    BootloaderInvocationError,
    InitramfsRegenerateError,
    NoSupportedInitramfsError,
)
from edid_wizard._platform_contract import SECURE_BOOT_GUID, UKI_CMDLINE_DROPIN_NAME
from edid_wizard.persist import firmware as persist_firmware

ARG_HDMI = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
ARG_DP = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
FW_HDMI = "/lib/firmware/edid/card0-HDMI-A-1.bin"
FW_DP = "/lib/firmware/edid/card0-DP-1.bin"


def _completed(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _sbctl_enrolled_proc() -> subprocess.CompletedProcess[bytes]:
    payload = json.dumps({"installed": True, "setup_mode": False, "secure_boot": True}).encode("utf-8")
    return _completed(0, payload)


def _cpio_entry(name: str, mode: int, data: bytes) -> bytes:
    name_bytes = name.encode("ascii") + b"\x00"
    header = (
        "070701"
        f"{0:08x}{mode:08x}{0:08x}{0:08x}{1:08x}{0:08x}"
        f"{len(data):08x}{0:08x}{0:08x}{0:08x}{0:08x}"
        f"{len(name_bytes):08x}{0:08x}"
    ).encode("ascii")
    pad_name = b"\x00" * (-(110 + len(name_bytes)) % 4)
    pad_data = b"\x00" * (-len(data) % 4)
    return header + name_bytes + pad_name + data + pad_data


def _build_initrd_cpio(
    edid_files: dict[str, bytes] | None = None,
    *,
    include_init: bool = True,
) -> bytes:
    """Build a valid uncompressed Linux newc CPIO archive with optional EDID payloads."""
    chunks: list[bytes] = []
    if include_init:
        chunks.append(_cpio_entry("init", 0o100755, b"#!/bin/sh\n"))

    created_dirs: set[str] = set()

    def ensure_dir(path: str) -> None:
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            cur = "/".join(parts[:depth])
            if cur not in created_dirs:
                chunks.append(_cpio_entry(cur, 0o040755, b""))
                created_dirs.add(cur)

    ensure_dir("lib/firmware/edid")
    for rel_path, payload in (edid_files or {}).items():
        clean = rel_path.lstrip("/")
        if "/" in clean:
            ensure_dir(clean.rsplit("/", 1)[0])
        chunks.append(_cpio_entry(clean, 0o100644, payload))

    chunks.append(_cpio_entry("TRAILER!!!", 0, b""))
    return b"".join(chunks)


def _build_linux_hdrs(release: str) -> bytes:
    """Build a minimal Linux x86 real-mode boot header containing ``HdrS`` and version string."""
    buf = bytearray(0x600)
    buf[0x1F1] = 2  # setup_sects -> limit = 0x400, 0x200 + 0x400 == 0x600
    buf[0x202:0x206] = b"HdrS"
    offset = 0x100
    buf[0x20E:0x210] = offset.to_bytes(2, "little")
    version = f"{release} (builder@host)\x00".encode("ascii")
    buf[0x200 + offset : 0x200 + offset + len(version)] = version
    return bytes(buf)


def _build_pe_uki(
    sections: list[tuple[str, bytes]],
    *,
    pe32: bool = False,
) -> bytes:
    """Construct a valid synthetic PE32 or PE32+ image with optional COFF long section names."""
    e_lfanew = 0x80
    size_of_opt = 224 if pe32 else 240
    opt_magic = 0x10B if pe32 else 0x20B
    machine = 0x014C if pe32 else 0x8664

    sec_table_offset = e_lfanew + 4 + 20 + size_of_opt
    data_start = sec_table_offset + len(sections) * 40
    pad_before_data = (-data_start) % 16
    cur_offset = data_start + pad_before_data

    strtab_entries: list[bytes] = []
    strtab_cursor = 4
    sec_headers: list[bytes] = []
    sec_payloads: list[bytes] = []

    for name, payload in sections:
        encoded = name.encode("ascii")
        if len(encoded) <= 8:
            raw_name = encoded.ljust(8, b"\x00")
        else:
            raw_name = f"/{strtab_cursor}".encode("ascii").ljust(8, b"\x00")
            entry = encoded + b"\x00"
            strtab_entries.append(entry)
            strtab_cursor += len(entry)

        virtual_size = len(payload)
        raw_size = len(payload)
        ptr_to_raw = cur_offset if raw_size > 0 else 0
        sec_headers.append(
            struct.pack(
                "<8sIIIIIIHHI",
                raw_name,
                virtual_size,
                0,
                raw_size,
                ptr_to_raw,
                0,
                0,
                0,
                0,
                0,
            )
        )
        if raw_size > 0:
            sec_payloads.append(payload)
            cur_offset += raw_size

    ptr_to_symtab = cur_offset if strtab_entries else 0
    strtab_bytes = b""
    if strtab_entries:
        body = b"".join(strtab_entries)
        strtab_bytes = struct.pack("<I", 4 + len(body)) + body

    dos_hdr = b"MZ" + b"\x00" * (0x3C - 2) + struct.pack("<I", e_lfanew) + b"\x00" * (e_lfanew - 0x40)
    pe_sig = b"PE\x00\x00"
    coff_hdr = struct.pack("<HHIIIHH", machine, len(sections), 0, ptr_to_symtab, 0, size_of_opt, 0x0022)
    opt_hdr = struct.pack("<H", opt_magic) + b"\x00" * (size_of_opt - 2)

    return (
        dos_hdr
        + pe_sig
        + coff_hdr
        + opt_hdr
        + b"".join(sec_headers)
        + (b"\x00" * pad_before_data)
        + b"".join(sec_payloads)
        + strtab_bytes
    )


def _write_secure_boot(efivars: Path, enabled: bool) -> None:
    val = b"\x01" if enabled else b"\x00"
    (efivars / f"SecureBoot-{SECURE_BOOT_GUID}").write_bytes(b"\x07\x00\x00\x00" + val)


def _make_sbctl_keys(root: Path) -> Path:
    db_dir = root / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    (db_dir / "db.key").write_bytes(b"KEY")
    (db_dir / "db.pem").write_bytes(b"CERT")
    return root


def _write_standard_uki(
    efi_path: Path,
    *,
    cmdline: str = "root=UUID=1234 rw quiet",
    edid_files: dict[str, bytes] | None = None,
    uname: str | None = "6.12.8-arch1-1",
    linux_release: str | None = "6.12.8-arch1-1",
    pe32: bool = False,
) -> bytes:
    sections: list[tuple[str, bytes]] = [
        (".cmdline", cmdline.encode("utf-8") + b"\x00"),
        (".initrd", _build_initrd_cpio(edid_files)),
    ]
    if uname is not None:
        sections.append((".uname", uname.encode("utf-8") + b"\x00"))
    if linux_release is not None:
        sections.append((".linux", _build_linux_hdrs(linux_release)))
    blob = _build_pe_uki(sections, pe32=pe32)
    efi_path.parent.mkdir(parents=True, exist_ok=True)
    efi_path.write_bytes(blob)
    return blob


# ---------------------------------------------------------------------------
# PE/COFF inspection tests
# ---------------------------------------------------------------------------


class TestInspectUkiPeSections:
    @pytest.mark.parametrize("pe32", [False, True])
    def test_parses_pe32plus_pe32_long_names_and_empty_section(self, tmp_path: Path, pe32: bool) -> None:
        edid_bytes = b"\x00\xff\xff\xff\xff\xff\xff\x00" + b"\x11" * 120
        initrd = _build_initrd_cpio({"lib/firmware/edid/card0-HDMI-A-1.bin": edid_bytes})
        linux_hdr = _build_linux_hdrs("6.12.8-arch1-1")
        blob = _build_pe_uki(
            [
                (".cmdline", b"root=UUID=abc quiet\x00"),
                (".initrd", initrd),
                (".uname", b"6.12.8-arch1-1\x00"),
                (".linux", linux_hdr),
                (".bss", b""),
                (".sbat_long_section", b"sbat-data"),
            ],
            pe32=pe32,
        )
        efi = tmp_path / ("pe32.efi" if pe32 else "pe32plus.efi")
        efi.write_bytes(blob)

        parsed = uki.inspect_uki_pe_sections(efi)
        assert parsed[".cmdline"] == b"root=UUID=abc quiet\x00"
        assert parsed[".initrd"] == initrd
        assert parsed[".uname"] == b"6.12.8-arch1-1\x00"
        assert parsed[".linux"] == linux_hdr
        assert parsed[".bss"] == b""
        assert parsed[".sbat_long_section"] == b"sbat-data"

    def test_rejects_malformed_symlink_oversized_and_oob_pe(self, tmp_path: Path) -> None:
        # Missing file.
        with pytest.raises(ValueError, match="Cannot inspect PE file"):
            uki.inspect_uki_pe_sections(tmp_path / "missing.efi")

        # Directory.
        with pytest.raises(ValueError, match="non-regular"):
            uki.inspect_uki_pe_sections(tmp_path)

        # Symlink.
        good = tmp_path / "good.efi"
        _write_standard_uki(good)
        link = tmp_path / "link.efi"
        link.symlink_to(good)
        with pytest.raises(ValueError, match="non-regular"):
            uki.inspect_uki_pe_sections(link)

        # Oversized.
        with pytest.raises(ValueError, match="exceeds size limit"):
            uki.inspect_uki_pe_sections(good, max_bytes=32)

        # Truncated DOS header.
        short = tmp_path / "short.efi"
        short.write_bytes(b"MZ" + b"\x00" * 10)
        with pytest.raises(ValueError, match="Truncated DOS header"):
            uki.inspect_uki_pe_sections(short)

        # Bad MZ signature.
        bad_mz = tmp_path / "bad-mz.efi"
        bad_mz.write_bytes(b"NO" + b"\x00" * 0x100)
        with pytest.raises(ValueError, match="missing MZ"):
            uki.inspect_uki_pe_sections(bad_mz)

        # Bad e_lfanew (< 0x40 and out of bounds).
        for bad_off in (0x10, 0x5000):
            f = tmp_path / f"bad-off-{bad_off}.efi"
            buf = bytearray(0x100)
            buf[0:2] = b"MZ"
            buf[0x3C:0x40] = struct.pack("<I", bad_off)
            f.write_bytes(bytes(buf))
            with pytest.raises(ValueError, match="Invalid PE header offset"):
                uki.inspect_uki_pe_sections(f)

        # Bad PE\x00\x00 signature.
        bad_pe = tmp_path / "bad-pe.efi"
        buf = bytearray(0x100)
        buf[0:2] = b"MZ"
        buf[0x3C:0x40] = struct.pack("<I", 0x80)
        buf[0x80:0x84] = b"PE\x01\x00"
        bad_pe.write_bytes(bytes(buf))
        with pytest.raises(ValueError, match="missing PE"):
            uki.inspect_uki_pe_sections(bad_pe)

        # Unsupported optional header magic.
        bad_magic = bytearray(_build_pe_uki([(".cmdline", b"quiet\x00")]))
        opt_off = 0x80 + 4 + 20
        bad_magic[opt_off : opt_off + 2] = struct.pack("<H", 0x9999)
        bm_path = tmp_path / "bad-magic.efi"
        bm_path.write_bytes(bytes(bad_magic))
        with pytest.raises(ValueError, match="Unsupported PE optional header magic"):
            uki.inspect_uki_pe_sections(bm_path)

        # Truncated section table.
        trunc_sec = bytearray(_build_pe_uki([(".cmdline", b"quiet\x00")]))
        trunc_sec[0x80 + 4 + 2 : 0x80 + 4 + 4] = struct.pack("<H", 50)
        ts_path = tmp_path / "trunc-sec.efi"
        ts_path.write_bytes(bytes(trunc_sec))
        with pytest.raises(ValueError, match="Truncated PE section table"):
            uki.inspect_uki_pe_sections(ts_path)

        # Duplicate critical section.
        dup = tmp_path / "dup.efi"
        dup.write_bytes(_build_pe_uki([(".cmdline", b"a\x00"), (".cmdline", b"b\x00")]))
        with pytest.raises(ValueError, match="Duplicate critical PE section"):
            uki.inspect_uki_pe_sections(dup)

        # Out-of-bounds section raw data.
        oob = bytearray(_build_pe_uki([(".cmdline", b"quiet\x00")]))
        sec0 = 0x80 + 4 + 20 + 240
        oob[sec0 + 20 : sec0 + 24] = struct.pack("<I", 0xFFFFFF)
        oob_path = tmp_path / "oob.efi"
        oob_path.write_bytes(bytes(oob))
        with pytest.raises(ValueError, match="exceeds file bounds"):
            uki.inspect_uki_pe_sections(oob_path)

        # size_of_opt_header < 2 is rejected.
        for bad_opt_size in (0, 1):
            small_opt = bytearray(_build_pe_uki([(".cmdline", b"quiet\x00")]))
            small_opt[0x80 + 4 + 16 : 0x80 + 4 + 18] = struct.pack("<H", bad_opt_size)
            small_opt_path = tmp_path / f"small-opt-{bad_opt_size}.efi"
            small_opt_path.write_bytes(bytes(small_opt))
            with pytest.raises(ValueError, match="Malformed or truncated PE optional header"):
                uki.inspect_uki_pe_sections(small_opt_path)

        # Overlapping section headers whose cumulative copied bytes exceed max_bytes are rejected.
        payload = b"A" * 600
        overlap = bytearray(_build_pe_uki([(".s1", payload), (".s2", b""), (".s3", b""), (".s4", b"")]))
        sec_base = 0x80 + 4 + 20 + 240
        shared_ptr = struct.unpack_from("<I", overlap, sec_base + 20)[0]
        for idx in range(1, 4):
            off = sec_base + idx * 40
            overlap[off + 8 : off + 12] = struct.pack("<I", len(payload))
            overlap[off + 16 : off + 20] = struct.pack("<I", len(payload))
            overlap[off + 20 : off + 24] = struct.pack("<I", shared_ptr)
        assert len(overlap) < 2048
        overlap_path = tmp_path / "overlap.efi"
        overlap_path.write_bytes(bytes(overlap))
        with pytest.raises(ValueError, match="Cumulative PE section bytes"):
            uki.inspect_uki_pe_sections(overlap_path, max_bytes=2048)


# ---------------------------------------------------------------------------
# UkiBootBackend
# ---------------------------------------------------------------------------


class TestUkiBootBackend:
    def test_probe_and_discover_active_uki(self, tmp_path: Path) -> None:
        efi = tmp_path / "EFI" / "Linux" / "arch-linux.efi"
        _write_standard_uki(efi)

        # Exercise _uki_backends._run directly by mocking _subprocess.run.
        payload = json.dumps([{"type": "type2", "isDefault": True, "path": str(efi)}]).encode("utf-8")
        with patch.object(subproc, "run", return_value=_completed(0, payload)):
            assert uki.UkiBootBackend.probe() is True
            assert uki.UkiBootBackend().uki_path == efi

        # Discovery via root + efi fields.
        payload_efi = json.dumps(
            [{"type": "type2", "isDefault": True, "root": str(tmp_path), "efi": "/EFI/Linux/arch-linux.efi"}]
        ).encode("utf-8")
        with patch.object(uki, "_run", return_value=_completed(0, payload_efi)):
            assert uki.UkiBootBackend.probe() is True

        # Type #1 entry -> False.
        type1 = json.dumps([{"type": "type1", "isDefault": True, "path": "/boot/loader/entries/a.conf"}]).encode()
        with patch.object(uki, "_run", return_value=_completed(0, type1)):
            assert uki.UkiBootBackend.probe() is False

        # Recovery image as default -> False.
        rec = tmp_path / "EFI" / "Linux" / "arch-linux-edid-recovery.efi"
        _write_standard_uki(rec)
        rec_payload = json.dumps([{"type": "type2", "isDefault": True, "path": str(rec)}]).encode()
        with patch.object(uki, "_run", return_value=_completed(0, rec_payload)):
            assert uki.UkiBootBackend.probe() is False

        # Error / malformed JSON / OSError / TimeoutExpired -> False.
        for side_effect in (
            [_completed(1, stderr=b"err")],
            [_completed(0, b"not-json")],
            [_completed(0, b"{}")],
            [OSError("missing")],
            [subprocess.TimeoutExpired(["bootctl"], 30.0)],
        ):
            with patch.object(uki, "_run", side_effect=side_effect):
                assert uki.UkiBootBackend.probe() is False

        with (
            patch.object(uki, "_run", return_value=_completed(1)),
            pytest.raises(BootloaderInvocationError, match="Cannot identify"),
        ):
            _ = uki.UkiBootBackend().uki_path

    def test_recovery_uki_path_and_safety_preflight_gate(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        keys = _make_sbctl_keys(tmp_path / "keys")
        no_keys = tmp_path / "no-keys"
        no_keys.mkdir()
        cmdline_d = tmp_path / "cmdline.d"

        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi)

        # Refuse deriving recovery UKI from an already-recovery image.
        rec_efi = tmp_path / "arch-linux-edid-recovery.efi"
        _write_standard_uki(rec_efi)
        rec_be = uki.UkiBootBackend(uki_path=str(rec_efi), efivars_root=str(efivars))
        with pytest.raises(BootloaderInvocationError, match="recovery image"):
            rec_be.recovery_uki_path()

        # 1. Secure Boot unknown (None) -> preflight fails closed.
        be_unknown = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            efivars_root=str(efivars),
            sbctl_bin="/usr/bin/sbctl",
            sbctl_key_dirs=(str(keys),),
        )
        assert be_unknown.safety_state().enabled is None
        with pytest.raises(BootloaderInvocationError, match="Could not determine"):
            be_unknown.preflight(ARG_HDMI)

        # 2. Secure Boot ON without sbctl -> preflight fails closed.
        _write_secure_boot(efivars, True)
        be_sb_no_keys = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            efivars_root=str(efivars),
            sbctl_bin="",
            sbctl_key_dirs=(str(no_keys),),
        )
        assert be_sb_no_keys.safety_state().can_rebuild_uki is False
        with pytest.raises(BootloaderInvocationError, match="Secure Boot"):
            be_sb_no_keys.preflight(ARG_HDMI)

        # Default cmdline_dir is /etc/cmdline.d.
        default_be = uki.UkiBootBackend(uki_path=str(efi))
        assert default_be._cmdline_dir == Path("/etc/cmdline.d")
        assert default_be._cmdline_dropin_path() == Path("/etc/cmdline.d") / UKI_CMDLINE_DROPIN_NAME
        with patch("edid_wizard._subprocess.find_executable", return_value="/usr/bin/sbctl"):
            assert default_be._resolve_sbctl_bin() == "/usr/bin/sbctl"

        # 3. Secure Boot ON + sbctl keys + enrolled + sbctl verify exit 0 -> preflight passes.
        be_sb_ok = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
            sbctl_bin="/usr/bin/sbctl",
            sbctl_key_dirs=(str(keys),),
        )
        with (
            patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
            patch.object(uki, "_run", return_value=_completed(0)) as mock_verify,
        ):
            assert be_sb_ok.safety_state().uki_signer == "sbctl"
            assert be_sb_ok.safety_state().can_rebuild_uki is True
            assert be_sb_ok.recovery_uki_path() == tmp_path / "arch-linux-edid-recovery.efi"
            be_sb_ok.preflight(ARG_HDMI)
        mock_verify.assert_called_once_with(["/usr/bin/sbctl", "verify", str(efi)], timeout=uki._PROBE_TIMEOUT)

        # 3b. Secure Boot ON + enrolled, but sbctl verify fails / times out / errors -> preflight raises.
        for verify_effect, err_pattern in (
            ([_completed(1, stderr=b"not signed")], "not signed by the enrolled sbctl key"),
            ([subprocess.TimeoutExpired(["sbctl", "verify"], 30.0)], "Timed out verifying"),
            ([OSError("enoent")], "Cannot run sbctl verify"),
        ):
            with (
                patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
                patch.object(uki, "_run", side_effect=verify_effect),
                pytest.raises(BootloaderInvocationError, match=err_pattern),
            ):
                be_sb_ok.preflight(ARG_HDMI)

        # 3c. Secure Boot ON + sbctl keys present, but not enrolled -> preflight fails closed.
        unenrolled_payload = json.dumps({"installed": False, "setup_mode": True, "secure_boot": True}).encode("utf-8")
        with (
            patch.object(extra_bl, "_run", return_value=_completed(0, unenrolled_payload)),
            pytest.raises(BootloaderInvocationError, match="not enrolled"),
        ):
            be_sb_ok.preflight(ARG_HDMI)

        # 4. Secure Boot OFF -> preflight passes even without sbctl.
        _write_secure_boot(efivars, False)
        be_sb_off = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
            sbctl_bin="",
            sbctl_key_dirs=(str(no_keys),),
        )
        be_sb_off.preflight(ARG_HDMI)

        # Conflicting mapping in existing UKI .cmdline fails preflight.
        _write_standard_uki(efi, cmdline="root=UUID=1234 drm.edid_firmware=HDMI-A-1:edid/other.bin")
        with pytest.raises(BootloaderInvocationError, match="Conflicting"):
            be_sb_off.preflight(ARG_HDMI)

        # Manual drm.edid_firmware= in UKI .cmdline outside 90-edid-wizard.conf fails preflight.
        _write_standard_uki(efi, cmdline="root=UUID=1234 drm.edid_firmware=DP-1:edid/manual.bin")
        with pytest.raises(BootloaderInvocationError, match="manually configured drm.edid_firmware"):
            be_sb_off.preflight(ARG_HDMI)

        # Duplicate / extra drm.edid_firmware= token outside the drop-in also fails preflight.
        cmdline_d.mkdir(parents=True, exist_ok=True)
        (cmdline_d / UKI_CMDLINE_DROPIN_NAME).write_text(ARG_DP + "\n", encoding="utf-8")
        _write_standard_uki(
            efi,
            cmdline=f"root=UUID=1234 {ARG_DP} drm.edid_firmware=VGA-1:edid/manual.bin",
        )
        with pytest.raises(BootloaderInvocationError, match="manually configured drm.edid_firmware"):
            be_sb_off.preflight(ARG_HDMI)

        # Owned drm.edid_firmware= matching 90-edid-wizard.conf passes preflight cleanly.
        _write_standard_uki(efi, cmdline=f"root=UUID=1234 {ARG_DP}")
        be_sb_off.preflight(ARG_HDMI)

    def test_recovery_entry_copy_refusal_and_removal(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, False)

        efi = tmp_path / "arch-linux.efi"
        original_bytes = _write_standard_uki(efi)
        backend = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(tmp_path / "cmdline.d"),
            efivars_root=str(efivars),
            sbctl_bin="",
        )

        assert backend.has_recovery_entry() is False
        backend.install_recovery_entry("drm.edid_firmware=")
        recovery = backend.recovery_uki_path()
        assert recovery.is_file()
        assert recovery.read_bytes() == original_bytes
        assert backend.has_recovery_entry() is True

        # If primary UKI now carries drm.edid_firmware= while clean recovery exists, install is idempotent.
        _write_standard_uki(efi, cmdline=f"root=UUID=1234 {ARG_HDMI}")
        backend.install_recovery_entry("drm.edid_firmware=")
        assert recovery.read_bytes() == original_bytes

        # Removing recovery deletes the sibling cleanly.
        backend.remove_recovery_entry()
        assert not recovery.exists()
        assert backend.has_recovery_entry() is False
        backend.remove_recovery_entry()  # idempotent when absent

        # Refuses to copy a UKI that ALREADY carries drm.edid_firmware= when no clean recovery exists.
        with pytest.raises(BootloaderInvocationError, match="already contains drm.edid_firmware="):
            backend.install_recovery_entry("drm.edid_firmware=")

        # Symlink recovery refusal.
        recovery.symlink_to(efi)
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            backend.remove_recovery_entry()

    def test_cmdline_dropin_rebuild_sign_targets_and_rollback(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        keys = _make_sbctl_keys(tmp_path / "keys")
        cmdline_d = tmp_path / "cmdline.d"
        efi = tmp_path / "arch-linux.efi"
        orig_bytes = _write_standard_uki(efi, cmdline="root=UUID=1234 firmware_class.path=/lib/firmware")

        # 1. Secure Boot OFF: rebuild runs builder command only (no sbctl sign).
        _write_secure_boot(efivars, False)
        be_off = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
            sbctl_bin="",
        )
        be_off.add_kernel_arg(ARG_HDMI)
        dropin = cmdline_d / UKI_CMDLINE_DROPIN_NAME
        assert dropin.read_text(encoding="utf-8").strip() == ARG_HDMI

        calls_off: list[list[str]] = []

        def fake_rebuild_off(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            calls_off.append(list(cmd))
            if cmd == ["mkinitcpio", "-P"]:
                dropin_val = dropin.read_text(encoding="utf-8").strip()
                _write_standard_uki(
                    efi,
                    cmdline=f"root=UUID=1234 firmware_class.path=/lib/firmware {dropin_val}",
                )
            return _completed(0)

        with patch.object(uki, "_run", side_effect=fake_rebuild_off):
            be_off.rebuild_and_sign()
        assert calls_off == [["mkinitcpio", "-P"]]
        assert be_off.has_kernel_arg(ARG_HDMI) is True
        assert be_off.has_kernel_arg(ARG_HDMI, for_removal=True) is True

        targets = be_off.boot_targets()
        assert len(targets) == 1
        assert targets[0].kernel == efi and targets[0].initrd == efi and targets[0].canonical_first is True
        assert be_off.initrd_paths() == (efi,)

        # 2. Secure Boot ON + sbctl keys + enrolled: rebuild runs builder AND `sbctl sign -s <efi>`.
        _write_secure_boot(efivars, True)
        be_on = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            builder_cmd=["dracut", "--force", "--uefi", "--kver", "6.12.8-arch1-1", str(efi)],
            efivars_root=str(efivars),
            sbctl_bin="/usr/bin/sbctl",
            sbctl_key_dirs=(str(keys),),
        )
        calls_on: list[list[str]] = []

        def fake_rebuild_on(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            calls_on.append(list(cmd))
            return _completed(0)

        with (
            patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
            patch.object(uki, "_run", side_effect=fake_rebuild_on),
        ):
            be_on.rebuild_and_sign()
        assert calls_on == [
            ["dracut", "--force", "--uefi", "--kver", "6.12.8-arch1-1", str(efi)],
            ["/usr/bin/sbctl", "sign", "-s", str(efi)],
        ]

        # 3. Full transaction rollback restores UKI .efi, recovery .efi, and cmdline drop-in on sign failure.
        _write_standard_uki(efi, cmdline="root=UUID=1234 quiet")
        be_on.remove_kernel_arg(ARG_HDMI)
        assert not dropin.exists()
        pre_efi_bytes = efi.read_bytes()

        def fail_on_sign(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            if cmd[0] == "dracut":
                _write_standard_uki(efi, cmdline=f"root=UUID=1234 quiet {ARG_HDMI}")
                return _completed(0)
            return _completed(1, stderr=b"sbctl signing failed")

        with (
            patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
            patch.object(uki, "_run", side_effect=fail_on_sign),
            pytest.raises(BootloaderInvocationError, match="sbctl signing failed"),
            be_on.transaction(),
        ):
            be_on.install_recovery_entry("drm.edid_firmware=")
            be_on.add_kernel_arg(ARG_HDMI)
            be_on.rebuild_and_sign()

        assert efi.read_bytes() == pre_efi_bytes
        assert not be_on.recovery_uki_path().exists()
        assert not dropin.exists()

        # Timeout & OSError in _check_call.
        with (
            patch.object(uki, "_run", side_effect=subprocess.TimeoutExpired(["mkinitcpio"], 300.0)),
            pytest.raises(BootloaderInvocationError, match="timed out"),
        ):
            uki._check_call(["mkinitcpio", "-p", "linux"], "UKI rebuild", timeout=300.0)
        with (
            patch.object(uki, "_run", side_effect=OSError("missing")),
            pytest.raises(BootloaderInvocationError, match="cannot run"),
        ):
            uki._check_call(["mkinitcpio", "-p", "linux"], "UKI rebuild", timeout=300.0)
        assert orig_bytes != pre_efi_bytes

    def test_targeted_builder_resolution_mkinitcpio_presets_and_dracut(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, True)
        keys = _make_sbctl_keys(tmp_path / "keys")
        cmdline_d = tmp_path / "cmdline.d"
        preset_dir = tmp_path / "mkinitcpio.d"
        preset_dir.mkdir()

        efi = tmp_path / "EFI" / "Linux" / "arch-linux.efi"
        fallback_efi = tmp_path / "EFI" / "Linux" / "arch-linux-fallback.efi"
        orig_efi = _write_standard_uki(efi, uname="6.12.8-arch1-1")
        orig_fallback = _write_standard_uki(fallback_efi, uname="6.12.8-arch1-1")

        # Exercise _same_path and _parse_mkinitcpio_preset_ukis helpers directly.
        assert uki._same_path(efi, efi) is True
        assert uki._same_path(efi, Path(efi.parent / "." / efi.name)) is True
        assert uki._parse_mkinitcpio_preset_ukis(tmp_path / "missing.preset") == ((), [])

        # Single matching preset with default + fallback UKIs -> targeted mkinitcpio -p <preset>.
        preset = preset_dir / "linux.preset"
        preset.write_text(
            "# Linux preset\n"
            "PRESETS=('default' 'fallback')\n"
            f'default_uki="{efi.as_posix()}"\n'
            f'fallback_uki="{fallback_efi.as_posix()}"\n',
            encoding="utf-8",
        )
        be_mk = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            efivars_root=str(efivars),
            sbctl_bin="/usr/bin/sbctl",
            sbctl_key_dirs=(str(keys),),
            mkinitcpio_preset_dir=str(preset_dir),
            kernel_cmdline_file=str(tmp_path / "no-kernel-cmdline"),
        )

        def only_mk(name: str) -> str | None:
            return "/usr/bin/mkinitcpio" if name == "mkinitcpio" else None

        def only_dr(name: str) -> str | None:
            return "/usr/bin/dracut" if name == "dracut" else None

        with patch("edid_wizard._subprocess.find_executable", side_effect=only_mk):
            cmd, target_ukis = be_mk._resolve_builder_cmd(efi)
        assert cmd == ["/usr/bin/mkinitcpio", "-p", "linux"]
        assert target_ukis == (efi, fallback_efi)

        # rebuild_and_sign() runs targeted preset AND signs ALL preset UKIs under Secure Boot ON.
        sign_calls: list[list[str]] = []

        def fake_mk_rebuild(run_cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            sign_calls.append(list(run_cmd))
            return _completed(0)

        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
            patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
            patch.object(uki, "_run", side_effect=fake_mk_rebuild),
        ):
            be_mk.rebuild_and_sign()
        assert sign_calls == [
            ["/usr/bin/mkinitcpio", "-p", "linux"],
            ["/usr/bin/sbctl", "sign", "-s", str(efi)],
            ["/usr/bin/sbctl", "sign", "-s", str(fallback_efi)],
        ]

        # transaction() snapshots AND rolls back ALL preset UKIs (both default and fallback) on signing failure.
        def fail_second_sign(run_cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            if run_cmd == ["/usr/bin/mkinitcpio", "-p", "linux"]:
                _write_standard_uki(efi, cmdline=f"root=UUID=1234 {ARG_HDMI}")
                _write_standard_uki(fallback_efi, cmdline=f"root=UUID=1234 {ARG_HDMI}")
                return _completed(0)
            if run_cmd[-1] == str(fallback_efi):
                return _completed(1, stderr=b"fallback sign failed")
            return _completed(0)

        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
            patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
            patch.object(uki, "_run", side_effect=fail_second_sign),
            pytest.raises(BootloaderInvocationError, match="fallback sign failed"),
            be_mk.transaction(),
        ):
            be_mk.add_kernel_arg(ARG_HDMI)
            be_mk.rebuild_and_sign()
        assert efi.read_bytes() == orig_efi
        assert fallback_efi.read_bytes() == orig_fallback
        assert not (cmdline_d / UKI_CMDLINE_DROPIN_NAME).exists()

        # >1 matching presets is rejected.
        dup_preset = preset_dir / "linux-dup.preset"
        dup_preset.write_text(
            "PRESETS=('default')\n"
            f'default_uki="{efi.as_posix()}"\n',
            encoding="utf-8",
        )
        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
            pytest.raises(BootloaderInvocationError, match="Multiple mkinitcpio presets"),
        ):
            be_mk._resolve_builder_cmd(efi)
        dup_preset.unlink()

        # Dynamic / unresolvable *_uki in matching preset is rejected.
        preset.write_text(
            "PRESETS=('default' 'fallback')\n"
            f'default_uki="{efi.as_posix()}"\n'
            'fallback_uki="$HOME/dynamic.efi"\n',
            encoding="utf-8",
        )
        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
            pytest.raises(BootloaderInvocationError, match="dynamic or unresolvable"),
        ):
            be_mk._resolve_builder_cmd(efi)

        # 0 matching presets is rejected.
        preset.unlink()
        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
            pytest.raises(BootloaderInvocationError, match="No mkinitcpio preset"),
        ):
            be_mk._resolve_builder_cmd(efi)

        # Existing /etc/kernel/cmdline is rejected under mkinitcpio when using /etc/cmdline.d (or configured file).
        kernel_cmdline = tmp_path / "kernel-cmdline"
        kernel_cmdline.write_text("root=UUID=1234 rw\n", encoding="utf-8")
        be_kcmd = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir="/etc/cmdline.d",
            efivars_root=str(efivars),
            mkinitcpio_preset_dir=str(preset_dir),
            kernel_cmdline_file=str(kernel_cmdline),
        )
        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
            pytest.raises(BootloaderInvocationError, match=r"kernel-cmdline takes precedence"),
        ):
            be_kcmd._resolve_builder_cmd(efi)

        # dracut targeted rebuild uses --force --uefi --kver <kver> <efi> from .uname or .linux.
        with patch("edid_wizard._subprocess.find_executable", side_effect=only_dr):
            dr_cmd, dr_ukis = be_mk._resolve_builder_cmd(efi)
        assert dr_cmd == ["/usr/bin/dracut", "--force", "--uefi", "--kver", "6.12.8-arch1-1", str(efi)]
        assert dr_ukis == (efi,)

        efi_linux_only = tmp_path / "linux-only.efi"
        _write_standard_uki(efi_linux_only, uname=None, linux_release="6.12.5-zen1-1")
        with patch("edid_wizard._subprocess.find_executable", side_effect=only_dr):
            dr_cmd2, dr_ukis2 = be_mk._resolve_builder_cmd(efi_linux_only)
        assert dr_cmd2 == ["/usr/bin/dracut", "--force", "--uefi", "--kver", "6.12.5-zen1-1", str(efi_linux_only)]
        assert dr_ukis2 == (efi_linux_only,)

        # dracut rejects UKI without extractable kver in .uname or .linux.
        efi_no_kver = tmp_path / "no-kver.efi"
        _write_standard_uki(efi_no_kver, uname=None, linux_release=None)
        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=only_dr),
            pytest.raises(BootloaderInvocationError, match="Cannot determine kernel version"),
        ):
            be_mk._resolve_builder_cmd(efi_no_kver)

        # No supported builder or empty explicit builder_cmd is rejected.
        with (
            patch("edid_wizard._subprocess.find_executable", return_value=None),
            pytest.raises(BootloaderInvocationError, match="No supported UKI builder"),
        ):
            be_mk._resolve_builder_cmd(efi)
        with pytest.raises(BootloaderInvocationError, match="empty"):
            uki.UkiBootBackend(uki_path=str(efi), builder_cmd=[])._resolve_builder_cmd(efi)

    def test_expected_and_verify_firmware_mappings_for_uki(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, False)
        cmdline_d = tmp_path / "cmdline.d"
        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi, cmdline=f"root=UUID=1234 {ARG_DP}")
        (cmdline_d).mkdir(parents=True)
        (cmdline_d / UKI_CMDLINE_DROPIN_NAME).write_text(ARG_DP + "\n", encoding="utf-8")

        loader = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
            sbctl_bin="",
        )

        expected = bb.expected_firmware_mappings(loader, ARG_HDMI, remove=False)
        assert expected is not None
        assert FW_DP in expected.peer_paths

        loader.add_kernel_arg(ARG_HDMI)
        merged_cmdline = (cmdline_d / UKI_CMDLINE_DROPIN_NAME).read_text(encoding="utf-8").strip()
        _write_standard_uki(efi, cmdline=f"root=UUID=1234 {merged_cmdline}")

        assert bb.verify_firmware_mappings(loader, expected) is True
        assert bb.has_stored_kernel_arg(loader, ARG_HDMI) is True
        assert persist_firmware._should_remove_recovery_entry(loader, expected) is False

        # has_stored_kernel_arg delegates to has_kernel_arg(arg, for_removal=True) even with custom firmware_class.path.
        _write_standard_uki(efi, cmdline=f"root=UUID=1234 firmware_class.path=/custom {ARG_HDMI}")
        assert loader.has_kernel_arg(ARG_HDMI) is None
        assert loader.has_kernel_arg(ARG_HDMI, for_removal=True) is True
        assert bb.has_stored_kernel_arg(loader, ARG_HDMI) is True

        # Recovery removal policy returns True when no wizard mappings remain.
        empty_expected = bb.FirmwareMappings(entries=((efi, ()),), peer_paths=())
        assert persist_firmware._should_remove_recovery_entry(loader, empty_expected) is True

        # Drift in both UKI .cmdline and drop-in must raise BootloaderInvocationError.
        _write_standard_uki(efi, cmdline="root=UUID=1234 quiet")
        (cmdline_d / UKI_CMDLINE_DROPIN_NAME).write_text("", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError):
            bb.verify_firmware_mappings(loader, expected)


# ---------------------------------------------------------------------------
# UkiInitramfsBackend
# ---------------------------------------------------------------------------


class TestUkiInitramfsBackend:
    def test_probe_and_builder_resolution(self, tmp_path: Path) -> None:
        def only_mk(name: str) -> str | None:
            return "/usr/bin/mkinitcpio" if name == "mkinitcpio" else None

        with (
            patch.object(uki.UkiBootBackend, "probe", return_value=True),
            patch("edid_wizard._subprocess.find_executable", side_effect=only_mk),
        ):
            assert uki.UkiInitramfsBackend.probe() is True

        with (
            patch.object(uki.UkiBootBackend, "probe", return_value=True),
            patch("edid_wizard._subprocess.find_executable", return_value=None),
        ):
            assert uki.UkiInitramfsBackend.probe() is False

        # Inferring builder from uki_loader._builder_cmd and from dropin_path.
        efi = tmp_path / "arch.efi"
        _write_standard_uki(efi)
        dracut_loader = uki.UkiBootBackend(uki_path=str(efi), builder_cmd=["dracut", "--uefi"])
        assert uki.UkiInitramfsBackend(dracut_loader)._resolve_builder() == "dracut"

        mk_loader = uki.UkiBootBackend(uki_path=str(efi), builder_cmd=["mkinitcpio", "-P"])
        assert uki.UkiInitramfsBackend(mk_loader)._resolve_builder() == "mkinitcpio"

        plain_loader = uki.UkiBootBackend(uki_path=str(efi))
        dracut_dropin = str(tmp_path / "dracut.conf.d" / "90.conf")
        assert uki.UkiInitramfsBackend(plain_loader, dropin_path=dracut_dropin)._resolve_builder() == "dracut"

    @pytest.mark.parametrize("builder", ["mkinitcpio", "dracut"])
    def test_dropin_register_unregister_and_errors(self, tmp_path: Path, builder: str) -> None:
        efi = tmp_path / "arch.efi"
        _write_standard_uki(efi)
        loader = uki.UkiBootBackend(uki_path=str(efi))
        mk_dir = tmp_path / "mkinitcpio.conf.d"
        dr_dir = tmp_path / "dracut.conf.d"
        backend = uki.UkiInitramfsBackend(
            loader,
            builder=builder,  # type: ignore[arg-type]
            mkinitcpio_conf_d=str(mk_dir),
            dracut_conf_d=str(dr_dir),
        )

        assert backend.is_firmware_file_registered(FW_HDMI) is False
        backend.register_firmware_file(FW_HDMI)
        assert backend.is_firmware_file_registered(FW_HDMI) is True
        backend.register_firmware_file(FW_HDMI)  # idempotent
        backend.register_firmware_file(FW_DP)
        assert backend.is_firmware_file_registered(FW_DP) is True

        dropin = (mk_dir if builder == "mkinitcpio" else dr_dir) / UKI_CMDLINE_DROPIN_NAME
        body = dropin.read_text(encoding="utf-8")
        if builder == "mkinitcpio":
            assert f"FILES+=({FW_HDMI})" in body
            assert f"FILES+=({FW_DP})" in body
        else:
            assert f'install_items+=" {FW_HDMI} "' in body
            assert f'install_items+=" {FW_DP} "' in body

        backend.unregister_firmware_file(FW_HDMI)
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        assert backend.is_firmware_file_registered(FW_DP) is True
        backend.unregister_firmware_file(FW_HDMI)  # idempotent when absent

        backend.unregister_firmware_file(FW_DP)
        assert not dropin.exists()

        # Unrecognized drop-in line rejected.
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text("UNRECOGNIZED=1\n", encoding="utf-8")
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        with pytest.raises(InitramfsRegenerateError, match="Unrecognized line"):
            backend.register_firmware_file(FW_HDMI)

        # Symlink drop-in rejected.
        dropin.unlink()
        other = tmp_path / "other.conf"
        other.write_text("", encoding="utf-8")
        dropin.symlink_to(other)
        with pytest.raises(InitramfsRegenerateError, match="symlink"):
            backend.register_firmware_file(FW_HDMI)

    def test_target_kernel_releases_uname_linux_hdrs_and_filename_fallback(self, tmp_path: Path) -> None:
        # 1. From .uname section.
        efi_uname = tmp_path / "linux.efi"
        _write_standard_uki(efi_uname, uname="6.12.8-arch1-1", linux_release=None)
        be1 = uki.UkiInitramfsBackend(uki.UkiBootBackend(uki_path=str(efi_uname)), builder="mkinitcpio")
        assert be1.target_kernel_releases() == ("6.12.8-arch1-1",)

        # 2. Fallback to .linux HdrS header when .uname is absent (covers _kernel_release_from_linux_bytes).
        efi_linux = tmp_path / "linux-hdrs.efi"
        _write_standard_uki(efi_linux, uname=None, linux_release="6.12.5-zen1-1")
        be2 = uki.UkiInitramfsBackend(uki.UkiBootBackend(uki_path=str(efi_linux)), builder="mkinitcpio")
        assert be2.target_kernel_releases() == ("6.12.5-zen1-1",)

        # 3. Fallback to .efi filename stem when both .uname and .linux are absent.
        efi_stem = tmp_path / "vmlinuz-6.11.2-custom.efi"
        _write_standard_uki(efi_stem, uname=None, linux_release=None)
        be3 = uki.UkiInitramfsBackend(uki.UkiBootBackend(uki_path=str(efi_stem)), builder="mkinitcpio")
        assert be3.target_kernel_releases() == ("6.11.2-custom",)

        # 4. Raises NoSupportedInitramfsError when release cannot be determined.
        efi_unknown = tmp_path / "generic.efi"
        _write_standard_uki(efi_unknown, uname=None, linux_release=None)
        be4 = uki.UkiInitramfsBackend(uki.UkiBootBackend(uki_path=str(efi_unknown)), builder="mkinitcpio")
        with pytest.raises(NoSupportedInitramfsError, match="Cannot determine kernel release"):
            be4.target_kernel_releases()

    def test_regenerate_verify_cpio_and_transaction_rollback(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, False)

        edid_bytes = b"\x00\xff\xff\xff\xff\xff\xff\x00" + b"\x22" * 120
        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi, edid_files={"lib/firmware/edid/card0-HDMI-A-1.bin": edid_bytes})

        loader = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(tmp_path / "cmdline.d"),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
            sbctl_bin="",
        )
        backend = uki.UkiInitramfsBackend(
            loader,
            builder="mkinitcpio",
            mkinitcpio_conf_d=str(tmp_path / "mkinitcpio.conf.d"),
        )

        # Patch Path.read_bytes for FW_HDMI so host /lib/firmware is untouched.
        orig_read_bytes = Path.read_bytes

        def fake_read_bytes(self: Path) -> bytes:
            if self.as_posix() == FW_HDMI:
                return edid_bytes
            return orig_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", fake_read_bytes)

        # 1. Exact match in .initrd CPIO -> True.
        assert backend.verify_firmware_file(FW_HDMI) is True

        # 2. Absent file in .initrd CPIO -> False.
        assert backend.verify_firmware_file(FW_DP) is False

        # 3. Higher-priority updates/ override in .initrd CPIO -> None (logged warning).
        _write_standard_uki(
            efi,
            edid_files={
                "lib/firmware/edid/card0-HDMI-A-1.bin": edid_bytes,
                "lib/firmware/updates/edid/card0-HDMI-A-1.bin": b"\x99" * 128,
            },
        )
        assert backend.verify_firmware_file(FW_HDMI) is None

        # 4. Corrupt / non-CPIO .initrd -> None.
        efi.write_bytes(_build_pe_uki([(".cmdline", b"quiet\x00"), (".initrd", b"corrupt-not-cpio")]))
        assert backend.verify_firmware_file(FW_HDMI) is None

        # 5. regenerate() delegates to rebuild_and_sign and converts errors to InitramfsRegenerateError.
        _write_standard_uki(efi)
        with patch.object(uki, "_run", return_value=_completed(0)) as mock_run:
            backend.regenerate()
        assert mock_run.call_args.args[0] == ["mkinitcpio", "-P"]

        with (
            patch.object(uki, "_run", return_value=_completed(1, stderr=b"mkinitcpio failed")),
            pytest.raises(InitramfsRegenerateError, match="mkinitcpio failed"),
        ):
            backend.regenerate()

        # 6. UkiInitramfsBackend.transaction() snapshots only the drop-in (no duplicate copy of efi).
        pre_efi = efi.read_bytes()
        with pytest.raises(RuntimeError, match="abort"), backend.transaction(FW_HDMI):
            assert backend._files is not None
            assert efi not in backend._files.saved
            assert list(efi.parent.glob(".edid-rollback-*")) == []
            backend.register_firmware_file(FW_HDMI)
            efi.write_bytes(b"modified-without-loader-tx")
            raise RuntimeError("abort")
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        assert efi.read_bytes() == b"modified-without-loader-tx"

        # Combined loader + initramfs transaction restores BOTH drop-in and UKI .efi bytes on failure.
        efi.write_bytes(pre_efi)
        with (
            pytest.raises(RuntimeError, match="abort"),
            loader.transaction(),
            backend.transaction(FW_HDMI),
        ):
            backend.register_firmware_file(FW_HDMI)
            efi.write_bytes(b"corrupted-mid-build")
            raise RuntimeError("abort")
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        assert efi.read_bytes() == pre_efi

    def test_select_and_require_matching_loader_for_uki(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, False)
        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi)

        uki_loader = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(tmp_path / "cmdline.d"),
            efivars_root=str(efivars),
            sbctl_bin="",
        )
        uki_img = uki.UkiInitramfsBackend(
            uki_loader,
            builder="mkinitcpio",
            mkinitcpio_conf_d=str(tmp_path / "mkinitcpio.conf.d"),
        )
        dracut_img = ib.DracutBackend(conf_d=str(tmp_path / "dracut"))
        ostree_img = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(tmp_path / "staging"),
            dracut_conf_dir=str(tmp_path / "ostree-dracut"),
        )

        selected = ib.select_image_backend(uki_loader, [dracut_img, ostree_img, uki_img])
        assert selected is uki_img
        ib.require_matching_loader(uki_loader, selected)

        with pytest.raises(NoSupportedInitramfsError):
            ib.select_image_backend(uki_loader, [dracut_img, ostree_img])
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(uki_loader, dracut_img)
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(uki_loader, ostree_img)

        limine = extra_bl.LimineBackend(config_path=str(tmp_path / "limine.conf"), boot_root=str(tmp_path))
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(limine, uki_img)
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(ostree.RpmOstreeBootBackend(), uki_img)

        other_uki_loader = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(tmp_path / "cmdline.d"),
            efivars_root=str(efivars),
            sbctl_bin="",
        )
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(other_uki_loader, uki_img)


class TestE4UkiFixes:
    def test_e4_1_uki_permission_error_propagation(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, True)
        keys = _make_sbctl_keys(tmp_path / "keys")
        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi)

        # bootctl list permission denied propagates from _discover_active_uki.
        with (
            patch.object(uki, "_run", return_value=_completed(1, stderr=b"Permission denied")),
            pytest.raises(PermissionError),
        ):
            uki._discover_active_uki()

        # Unreadable sbctl key file escalates to PermissionError in UkiBootBackend.preflight.
        be = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(tmp_path / "cmdline.d"),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
            sbctl_bin="/usr/bin/sbctl",
            sbctl_key_dirs=(str(keys),),
        )
        real_open = Path.open

        def deny_key(self: Path, *args, **kwargs):
            if self.name == "db.key":
                raise PermissionError("root only")
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny_key)
        with pytest.raises(PermissionError, match="root only"):
            be.preflight(ARG_HDMI)
        monkeypatch.setattr(Path, "open", real_open)

        # sbctl verify permission denied propagates PermissionError.
        with (
            patch.object(extra_bl, "_run", return_value=_sbctl_enrolled_proc()),
            patch.object(uki, "_run", return_value=_completed(1, stderr=b"Permission denied")),
            pytest.raises(PermissionError),
        ):
            be.preflight(ARG_HDMI)

    def test_e4_3_uki_xbootldr_loader_conf_resolution(self, tmp_path: Path, caplog) -> None:
        esp = tmp_path / "efi"
        (esp / "loader").mkdir(parents=True)
        esp_loader = esp / "loader" / "loader.conf"
        esp_loader.write_text("timeout 0\n", encoding="utf-8")
        efi = tmp_path / "boot" / "EFI" / "Linux" / "arch-linux.efi"
        _write_standard_uki(efi)

        be = uki.UkiBootBackend(efivars_root=str(tmp_path / "efivars"))
        list_payload = json.dumps([{"type": "type2", "isDefault": True, "path": str(efi)}]).encode("utf-8")

        def fake_bootctl(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            if "--print-esp-path" in cmd:
                return _completed(0, f"{esp}\n".encode())
            return _completed(0, list_payload)

        with patch.object(uki, "_run", side_effect=fake_bootctl):
            assert be._resolve_loader_conf_path() == esp_loader

        # Missing loader.conf warns when unhiding is active.
        esp_loader.unlink()
        with (
            patch.object(uki, "_run", side_effect=fake_bootctl),
            be._changes() as files,
            caplog.at_level("WARNING", logger="edid_wizard._uki_backends"),
        ):
            be._sync_loader_timeout(files, active=True)
        assert any("not found" in rec.message for rec in caplog.records)

    def test_e4_8_preflight_builder_mixed_fallback_and_dracut_cmdline(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, False)
        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi, uname="6.12.8-arch1-1")
        preset_dir = tmp_path / "mkinitcpio.d"
        preset_dir.mkdir()
        cmdline_d = tmp_path / "cmdline.d"
        kcmd = tmp_path / "kernel-cmdline"
        kcmd.write_text("root=UUID=1234 rw\n", encoding="utf-8")

        be = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_d),
            efivars_root=str(efivars),
            mkinitcpio_preset_dir=str(preset_dir),
            kernel_cmdline_file=str(kcmd),
        )
        img = uki.UkiInitramfsBackend(be)

        def both_builders(name: str) -> str | None:
            if name == "mkinitcpio":
                return "/usr/bin/mkinitcpio"
            if name == "dracut":
                return "/usr/bin/dracut"
            return None

        # Mixed host with no matching mkinitcpio preset falls back to dracut for BOTH adapters,
        # and passes --kernel-cmdline from kernel_cmdline_file when cmdline_dir has no other drop-in.
        with patch.object(uki._subproc, "find_executable", side_effect=both_builders):
            cmd, target_ukis = be._resolve_builder_cmd(efi)
            assert cmd == [
                "/usr/bin/dracut",
                "--force",
                "--uefi",
                "--kver",
                "6.12.8-arch1-1",
                "--kernel-cmdline",
                "root=UUID=1234 rw",
                str(efi),
            ]
            assert target_ukis == (efi,)
            assert img._resolve_builder() == "dracut"
            # preflight() calls _resolve_builder_cmd() and succeeds.
            be.preflight(ARG_HDMI)

            # When another *.conf exists in cmdline_dir, dracut does not override it with kernel_cmdline_file.
            cmdline_d.mkdir(parents=True, exist_ok=True)
            (cmdline_d / "10-user.conf").write_text("root=UUID=other rw\n", encoding="utf-8")
            cmd2, _ = be._resolve_builder_cmd(efi)
            assert "--kernel-cmdline" not in cmd2

        # Unmatched mkinitcpio preset (no dracut) fails during preflight(), not only transaction().
        def only_mk(name: str) -> str | None:
            return "/usr/bin/mkinitcpio" if name == "mkinitcpio" else None

        with (
            patch.object(uki._subproc, "find_executable", side_effect=only_mk),
            pytest.raises(BootloaderInvocationError, match=str(kcmd.name)),
        ):
            be.preflight(ARG_HDMI)

    def test_e4_15_preflight_checks_esp_free_space(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        import types

        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, False)
        efi = tmp_path / "arch-linux.efi"
        _write_standard_uki(efi)
        be = uki.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(tmp_path / "cmdline.d"),
            builder_cmd=["mkinitcpio", "-P"],
            efivars_root=str(efivars),
        )
        monkeypatch.setattr(
            uki.os, "statvfs", lambda _p: types.SimpleNamespace(f_bavail=1, f_frsize=512), raising=False,
        )
        with pytest.raises(BootloaderInvocationError, match="Insufficient free space"):
            be.preflight(ARG_HDMI)
