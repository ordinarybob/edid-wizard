"""Distribution boundaries and installation checks run from a fresh build directory."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

import pytest

from edid_wizard import __version__
from tests.release_build import PROJECT, stage_sources


def test_missing_local_checker_cannot_import_a_namesake(tmp_path):
    script = tmp_path / "governance_check.py"
    shutil.copyfile(PROJECT / script.name, script)
    fake = tmp_path / "external" / "govcheck"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text("raise RuntimeError('unrelated module imported')\n", encoding="utf-8")
    (fake / "api.py").write_text("def main(): pass\n", encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(fake.parent))
    command = [sys.executable, "-B", str(script), "--help"]
    missing = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
    assert missing.returncode != 0 and "govcheck/api.py" in missing.stderr
    assert "Traceback" not in missing.stderr and "unrelated module" not in missing.stderr
    local = tmp_path / "govcheck"
    local.mkdir()
    (local / "__init__.py").touch()
    (local / "api.py").write_text("def main(): print('local checker')\n", encoding="utf-8")
    ready = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
    assert ready.returncode == 0 and ready.stdout.strip() == "local checker"


def _check_wheel(path: Path, stage: Path, files: set[str]) -> None:
    with zipfile.ZipFile(path) as wheel:
        names = set(wheel.namelist())
        assert {name for name in names if name.startswith("edid_wizard/")} == files
        assert {name for name in names if name.endswith(".json")} == {"edid_wizard/web/static/strings.json"}
        assert all(name in files or name.startswith(f"edid_wizard-{__version__}.dist-info/") for name in names)
        for name in files:
            assert wheel.read(name) == (stage / name).read_bytes()
        info = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = BytesParser().parsebytes(wheel.read(info))
        assert metadata["Version"] == __version__
        assert metadata["License-Expression"] == "MIT"
        assert wheel.read(info.removesuffix("METADATA") + "licenses/LICENSE") == (stage / "LICENSE").read_bytes()
        for extra in ("dev", "gui", "e2e"):
            assert any("flask" in req.lower() and f'"{extra}"' in req for req in metadata.get_all("Requires-Dist"))
        record = info.removesuffix("METADATA") + "RECORD"
        entries = list(csv.reader(io.StringIO(wheel.read(record).decode())))
        assert {row[0] for row in entries} == names
        for name, digest, size in entries:
            if name == record:
                continue
            payload = wheel.read(name)
            expected = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=")
            assert digest == "sha256=" + expected.decode() and int(size) == len(payload)


@pytest.mark.release
def test_distribution_and_installed_entry_points(tmp_path):
    """Build from a clean source copy. Inspect and install a wheel built from the sdist."""
    stage = tmp_path / "source"
    stage_sources(stage)
    files = {
        p.relative_to(stage).as_posix()
        for p in (stage / "edid_wizard").rglob("*")
        if p.is_file() and not p.name.startswith(".")
    }
    # A saved report beside an example, asset or reference must stay out of both archives.
    for folder in ("examples", "edid_wizard/web/static", "standards"):
        (stage / folder / "local-inspection.json").write_bytes(b'{"serial_number":3917286045}')
    (stage / "fixtures/local-capture.bin").write_bytes(b"private sample")
    dist = tmp_path / "artifacts"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in env.get("PYTHONPATH", "").split(os.pathsep) if value and Path(value).resolve() != PROJECT
    )

    def run(*args: str, cwd: Path = tmp_path, timeout: int = 150) -> str:
        proc = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        assert proc.returncode == 0, (proc.stdout + proc.stderr)[-5000:]
        return proc.stdout.strip()

    run(sys.executable, "-m", "build", "--no-isolation", "--outdir", str(dist), cwd=stage)
    (wheel,) = dist.glob("*.whl")
    (sdist,) = dist.glob("*.tar.gz")
    assert wheel.name == f"edid_wizard-{__version__}-py3-none-any.whl"
    with tarfile.open(sdist) as source:
        names = {name.partition("/")[2] for name in source.getnames()}
        assert files.issubset(names)
        references = {
            p.relative_to(PROJECT).as_posix(): p.read_bytes()
            for p in (PROJECT / "standards").rglob("*")
            if p.is_file() and p.suffix in {".py", ".md", ".json", ".csv"}
        }
        assert {"standards/check.py", "standards/fingerprints.json", "standards/README.md"} <= references.keys()
        assert {name for name in names if name.startswith("standards/") and Path(name).suffix} == references.keys()
        # Only the two reviewed sample files belong in the source distribution.
        samples = {
            "fixtures/lg-g4-oled.bin": "30560364bfcb22e97d89d22912c13fbc2645a6e8f7c0816cfe3b18e938a99221",
            "fixtures/lg-g4-oled.decode.txt": "39eac2c7cdd63a447f46bf01decfa2277fe08b1f03178d1ae0cf9e7de81dc190",
        }
        assert {name for name in names if name.startswith("fixtures/")} == samples.keys()
        assert {name for name in names if name.startswith("examples/")} == {
            "examples/edid-wizard.desktop",
            "examples/add-timing.json",
            "examples/limit-refresh.json",
            "examples/limit-vrr.json",
            "examples/vertical-total.json",
        }
        assert not any(name.endswith("local-inspection.json") for name in names)
        for member in source.getmembers():
            key = member.name.partition("/")[2]
            if key in samples:
                assert member.isfile()
                payload = source.extractfile(member).read()
                if key.endswith(".txt"):
                    payload = payload.replace(b"\r\n", b"\n")
                assert hashlib.sha256(payload).hexdigest() == samples[key], key
            if key in references:
                assert member.isfile() and source.extractfile(member).read() == references[key]
        assert {
            "LICENSE",
            "README.md",
            "QUICKSTART.md",
            "TROUBLESHOOTING.md",
            "CONTRIBUTING.md",
            "PRINCIPLES.md",
            "STANDARDS.md",
            "INSTALL.md",
            "CHANGELOG.md",
            "HOW-TO-RUN.txt",
            "tests/cross-distro/probe.py",
            "scripts/test-release",
            "scripts/test-cross-distro",
            "tests/installed_probe.py",
            "scripts/test-e2e",
        } <= names
        assert not any(name.startswith(("govcheck/", "pentad/", "Binaries/", "supplements/")) for name in names)
    _check_wheel(wheel, stage, files)

    installed = tmp_path / "installed"
    run(
        sys.executable,
        "-m",
        "pip",
        "install",
        "--target",
        str(installed),
        "--no-deps",
        "--no-index",
        "--no-cache-dir",
        "--no-compile",
        str(wheel),
    )
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(installed), env["PYTHONPATH"])))
    script = installed / "bin" / ("edid-wizard.exe" if os.name == "nt" else "edid-wizard")
    assert run(str(script), "--version") == __version__
    # Run each independent reference against the wheel installed from this source archive.
    run(sys.executable, "-I", "-B", "-X", "utf8", str(stage / "standards/check.py"), str(installed), timeout=1800)
    assert run(sys.executable, "-m", "edid_wizard", "--version") == __version__
    shutil.copyfile(stage / "fixtures/lg-g4-oled.bin", tmp_path / "display.bin")
    shutil.copytree(stage / "examples", tmp_path / "examples")
    report = json.loads(run(str(script), "inspect", "display.bin", "--json"))
    assert report["size"] == 512 and len(report["modes"]) == 48 and not report["unresolved"]
    probe = tmp_path / "installed_probe.py"
    shutil.copyfile(stage / "tests" / probe.name, probe)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    run(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--confcutdir", str(tmp_path), probe.name)


@pytest.mark.release
def test_published_commands_and_local_links():
    """Parse device commands without dispatching them, including all recovery arguments."""
    from edid_wizard.cli import build_parser

    parser = build_parser()
    verbs = set()
    reviewed = {
        "write", "write-group", "persist", "persist-group", "unpersist-group",
        "persist-model", "unpersist-model", "reset-all", "clear-override", "reprobe",
    }
    recovery_groups = set()
    scan_groups = set()
    profiles = set()
    confirmations = set()
    installations = set()
    guides = (
        "README.md",
        "QUICKSTART.md",
        "HOW-TO-RUN.txt",
        "TROUBLESHOOTING.md",
        "STANDARDS.md",
        "CONTRIBUTING.md",
        "INSTALL.md",
        "PRINCIPLES.md",
        "CHANGELOG.md",
    )
    for file in guides:
        content = (PROJECT / file).read_text(encoding="utf-8")
        for ref in re.findall(r"\]\(([^)]+)\)", content):
            if not ref.startswith("https://"):
                assert (PROJECT / ref.partition("#")[0]).exists(), (file, ref)
        previews = {}
        for line in content.replace("\\\n", "").splitlines():
            if not line.lstrip().startswith(("edid-wizard ", '"$ew" ', 'sudo "$ew" ')):
                continue
            parts = shlex.split(line)
            args = parts[2:] if parts[0] == "sudo" else parts[1:]
            if "--help" in args or "--version" in args:
                continue
            parsed = parser.parse_args(args)
            verbs.add(parsed.command)
            if parsed.command in reviewed:
                assert parsed.dry_run != parsed.confirm, (file, line)
                assert parsed.review_sha256 == ("$review" if parsed.confirm else None), (file, line)
                prior = getattr(parsed, "previous_installation_id", None)
                options = {
                    key: value for key, value in vars(parsed).items()
                    if key not in {"dry_run", "confirm", "review_sha256", "previous_installation_id"}
                }
                if parsed.dry_run:
                    assert prior is None, (file, line)
                    previews[parsed.command] = options
                else:
                    assert previews.get(parsed.command) == options, (file, line)
                    confirmations.add(parsed.command)
                    if parsed.command == "reprobe":
                        assert parsed.connector == "$port"
                        scan_groups.add(tuple(parsed.additional_connectors))
                    if parsed.command == "clear-override":
                        assert parsed.rescan != parsed.disconnected and parsed.connector == "$port"
                        recovery_groups.add((parsed.rescan, tuple(parsed.additional_connectors)))
                    if parsed.command == "persist":
                        assert prior in (None, "$previous"), (file, line)
                        installations.add((file, parsed.method, prior))
            if parsed.command in {"persist-model", "unpersist-model"} and parsed.profile:
                assert parsed.original is None and parsed.profile == ["$HOME/model.json"]
                profiles.add(parsed.command)
            if parsed.command in {"verify", "confirm", "unpersist"}:
                assert parsed.installation_id == "$id"
            if parsed.command == "unpersist-group":
                assert parsed.installation == [["$port", "$id"], ["$other", "$other_id"]]
            if hasattr(parsed, "connector"):
                if parsed.connector == "$other":
                    assert parsed.command == "persist-status"
                else:
                    assert parsed.connector in (None, "$port", "card1-HDMI-A-1")
    assert {
        "read", "write", "write-group", "verify", "confirm", "persist", "persist-group",
        "unpersist", "unpersist-group", "restore-override",
    } <= verbs
    assert confirmations == reviewed
    assert recovery_groups == {(True, ()), (True, ("$other",)), (False, ())}
    assert scan_groups == {(), ("$other",)}
    assert "export-model" in verbs and profiles == {"persist-model", "unpersist-model"}
    assert {
        ("INSTALL.md", "udev", "$previous"),
        ("QUICKSTART.md", "firmware", None),
        ("QUICKSTART.md", "firmware", "$previous"),
    } <= installations
    launcher = (PROJECT / "examples/edid-wizard.desktop").read_text(encoding="utf-8")
    assert "Terminal=false" in launcher and "Exec=edid-wizard gui --port 0" in launcher
