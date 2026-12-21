"""Offline Linux integration checks. No graphics devices or system files are opened."""
from __future__ import annotations

import csv
import os
import shlex
import sys
import tempfile
from itertools import pairwise
from pathlib import Path, PurePosixPath
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Run python3 -I -B check.py SOURCE_DIR without optimization")
SOURCE = Path(sys.argv[1]).resolve()
if not (SOURCE / "edid_wizard/system.py").is_file():
    raise SystemExit("The specified source directory does not contain EDID Wizard")
sys.path.insert(0, str(SOURCE))

from edid_wizard import persist, system
from edid_wizard._bootloader_backends import _effective_mappings, kernel_arg_present
from edid_wizard._errors import PersistError
from edid_wizard._initramfs_backends import DracutBackend
from edid_wizard._naming import extract_card_number, extract_connector_suffix, validate_connector
from edid_wizard.persist import _kernel, firmware

KEY = "drm.edid_firmware="


def rejects(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except (ValueError, PersistError):
        return
    raise AssertionError(f"{fn.__name__} accepted a conflicting or unsupported input")


def connectors():
    with (HERE / "connectors.csv").open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [int(r["value"]) for r in rows] == list(range(21))
    for row in rows:
        kind = row["name"]
        for card in (0, 63, 192, 1048575):
            for index in (1, 10, 1000, 2147483647):
                connector = f"card{card}-{kind}-{index}"
                assert extract_card_number(connector) == str(card)
                assert extract_connector_suffix(connector) == f"{kind}-{index}"
                arg = firmware.get_firmware_kernel_param(connector)
                assert arg == f"{KEY}{kind}-{index}:edid/{connector}.bin"
    for invalid in ("card1048576-DP-1", "card0-DP-0", "card0-DP-2147483648", "card0-DP-1\n"):
        rejects(validate_connector, invalid)
    with tempfile.TemporaryDirectory() as root:
        short, longer = "card0-DP-1", "card192-DP-10"
        for name in (short, longer):
            (Path(root) / name).mkdir()
        ports = system.list_drm_connectors(drm_base=root)
        assert ports == [short, longer]
        with patch.object(persist, "list_drm_connectors", return_value=ports):
            rejects(firmware.check_firmware_selector, short)
            firmware.check_firmware_selector(longer)

        # Same connector suffix on another card. The property can change without any mode-list change.
        peer = "card192-DP-1"
        (Path(root) / peer).mkdir()
        for name, data in ((short, b"a" * 128), (peer, b"b" * 128)):
            port = Path(root) / name
            (port / "status").write_bytes(b"connected\n")
            (port / "edid").write_bytes(data)
            (port / "modes").write_bytes(b"1024x768\n")
        assert system.read_edid_from_drm(short, drm_base=root) == b"a" * 128
        replacement = b"c" * 256
        (Path(root) / short / "edid").write_bytes(replacement)
        assert system.read_edid_from_drm(short, drm_base=root) == replacement
        assert (Path(root) / short / "modes").read_bytes() == b"1024x768\n"
        assert system.read_edid_from_drm(peer, drm_base=root) == b"b" * 128
        (Path(root) / short / "status").write_bytes(b"disconnected\n")
        rejects(system.read_edid_from_drm, short, drm_base=root)
        assert system.read_edid_from_drm(short, drm_base=root, raw=True) == replacement


def events():
    from edid_wizard.persist.udev import render_rule

    for card, suffix in (("0", "Virtual-1"), ("0", "HDMI-A-1"), ("192", "DP-10"), ("1048575", "Virtual-12")):
        port = f"card{card}-{suffix}"
        for service in (True, False):
            rule = render_rule(port, oneshot=not service, systemd=service)
            generic, current, fallback = [line for line in rule.splitlines() if f'KERNEL=="card{card}"' in line]
            assert all('ENV{HOTPLUG}=="1"' in x and 'ENV{PROPERTY}==""' in x
                       for x in (generic, current, fallback))
            assert 'ENV{CONNECTOR}==""' in generic and "PROGRAM==" not in generic
            assert f'TEST=="/sys/class/drm/{port}/connector_id"' in current
            assert f'$env{{CONNECTOR}} = $attr{{{port}/connector_id}}' in current
            assert f'TEST!="/sys/class/drm/{port}/connector_id"' in fallback
            assert all('ENV{CONNECTOR}=="[1-9]*"' in x and 'ENV{CONNECTOR}!="*[!0-9]*"' in x
                       for x in (current, fallback))
            # Check the whole predicate, including the argument boundary around the connector header.
            command = fallback.split('PROGRAM=="', 1)[1].split('"', 1)[0]
            for number in ("31", "39", "310"):
                assert shlex.split(command.replace("$env{CONNECTOR}", number)) == [
                    "/bin/grep", "-Fxq", f"connector[{number}]: {suffix}", f"/sys/kernel/debug/dri/{card}/state",
                ]


def parameters():
    with (HERE / "mappings.csv").open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        assert kernel_arg_present(row["options"], KEY + row["requested"]) == (row["present"] == "yes"), row
        assert row["present"] in ("yes", "no")
    assert _effective_mappings(["quiet", KEY + "a", KEY + "b", "--", KEY + "c"]) == ["b"]
    assert _effective_mappings([KEY + "a", '"--"', KEY + "b"]) == ["a"]
    arg = firmware.get_firmware_kernel_param("card0-DP-10")
    owned = arg.partition("=")[2].encode()
    with tempfile.TemporaryDirectory() as directory, patch.object(_kernel, "_ROOT", Path(directory)):
        param = Path(directory) / "sys/module/drm/parameters/edid_firmware"
        assert _kernel.running_firmware_mapping(arg) is None
        param.parent.mkdir(parents=True)
        for value, present in [
            (owned, True), (owned + b"\n", True), (b"DP-1:other," + owned, False),
            (owned + b",DP-1:other", True), (owned + b" extra", False), (b"", False),
        ]:
            param.write_bytes(value + b"\n")
            assert _kernel.running_firmware_mapping(arg) is present
    assert _kernel._OPTION == "CONFIG_DRM_LOAD_EDID_FIRMWARE"


def adapter():
    connector = "card192-DP-1"
    with tempfile.TemporaryDirectory() as root:
        system.validate_driver_capacity(connector, bytes(2048), drm_base=root)
        with patch.object(Path, "readlink", return_value=Path("nvidia")) as link:
            rejects(system.validate_driver_capacity, connector, bytes(2176), drm_base=root)
            link.assert_called_once()
        with patch.object(Path, "readlink", return_value=Path("nouveau")):
            system.validate_driver_capacity(connector, bytes(2176), drm_base=root)


def amd_capacity():
    # Only the size and driver binding matter here. The HDMI probes check EDID syntax.
    connector = "card192-DP-1"
    with tempfile.TemporaryDirectory() as root, patch.object(Path, "readlink", return_value=Path("amdgpu")):
        system.validate_driver_capacity(connector, bytes(16 * 128), drm_base=root)
        oversized = bytearray(17 * 128)
        oversized[126] = 1
        oversized[128:135] = bytes.fromhex("02 03 07 00 e2 78 10")
        try:
            system.validate_driver_capacity(connector, bytes(oversized), drm_base=root)
        except ValueError as exc:
            assert "AMD" in str(exc) and "2048" in str(exc), exc
        else:
            raise AssertionError("amdgpu accepted 17 blocks despite its 2048-byte buffer")


def record(name, data, *, mode=0o100644):
    name = name.encode() + b"\0"
    fields = [1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name), 0]
    body = b"070701" + b"".join(f"{v:08x}".encode() for v in fields) + name
    return body + bytes(-len(body) % 4) + data + bytes(-len(data) % 4)


def firmware_archive(filename, entries):
    # Linux needs each parent before its children and a link from /lib to the merged /usr tree.
    body = record("init", b"init", mode=0o100755) + record("lib", b"usr/lib", mode=0o120777)
    directories = set()
    for prefix, data in entries:
        path = PurePosixPath("usr/lib/firmware", prefix, filename)
        for parent in reversed(path.parents):
            if parent.parts and parent not in directories:
                body += record(str(parent), b"", mode=0o040755)
                directories.add(parent)
        body += record(str(path), data)
    return body + record("TRAILER!!!", b"")


def firmware_paths():
    filename = "edid/card0-HDMI-A-1.bin"
    target = "/lib/firmware/" + filename
    data, other = b"a" * 128, b"b" * 128
    priority = ("updates/6.12", "updates", "6.12")
    with (
        tempfile.TemporaryDirectory() as directory,
        patch.object(_kernel, "_ROOT", Path(directory)),
        patch.object(_kernel, "_running_release", return_value="6.13"),
    ):
        root = Path(directory)
        image = root / "initramfs-6.12.img"
        builder = DracutBackend(conf_d=directory)
        assert builder.bind_images((image,))

        def verify(*copies):
            image.write_bytes(firmware_archive(filename, (("", data), *copies)))
            with patch.object(Path, "read_bytes", return_value=data):
                return builder.verify_firmware_file(target)

        assert verify() is True
        for prefix in (*priority, "updates/6.120", "6.120"):
            # An unreadable archive also returns None. Prove the same layout works with matching bytes.
            assert verify((prefix, data)) is True, prefix
            expected = None if prefix in priority else True
            assert verify((prefix, other)) is expected, prefix
            file = root / prefix / filename
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
            if prefix in priority:
                rejects(firmware._check_search_order, root / filename, ("6.12",))
            else:
                firmware._check_search_order(root / filename, ("6.12",))
            file.unlink()
        for higher, lower in pairwise(priority):
            for first, second in ((higher, lower), (lower, higher)):
                for winner, loser, expected in ((data, other, True), (other, data, None)):
                    copies = [(prefix, winner if prefix == higher else loser) for prefix in (first, second)]
                    assert verify(*copies) is expected, (first, second, winner)

        # The running kernel and the selected next boot can search different release directories.
        running = root / "updates/6.13" / filename
        running.parent.mkdir(parents=True)
        running.write_bytes(other)
        rejects(firmware._check_search_order, root / filename, ("6.12",))
        param = root / "sys/module/firmware_class/parameters/path"
        param.parent.mkdir(parents=True)
        param.write_bytes(os.fsencode(root) + b"\n")
        (root / filename).parent.mkdir(exist_ok=True)
        (root / filename).write_bytes(data)
        firmware._check_search_order(root / filename, ("6.12",))
        running.unlink()
        custom = root / "custom"
        param.write_bytes(os.fsencode(custom) + b"\n\n")
        (custom / filename).parent.mkdir(parents=True)
        (custom / filename).write_bytes(b"b" * 128)
        rejects(firmware._check_search_order, root / filename, ("6.12",))


if __name__ == "__main__":
    import logging
    logging.disable(logging.WARNING)
    connectors()
    events()
    parameters()
    adapter()
    amd_capacity()
    firmware_paths()
    print("Linux: 21 DRM connector types, selector ordering, driver limits and firmware precedence agree.")
