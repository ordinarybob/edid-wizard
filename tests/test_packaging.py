"""Structural, metadata, Polkit-alignment, and workflow checks for packaging assets."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from edid_wizard import __version__, _polkit
from edid_wizard._polkit_contract import (
    ACTION_LIVE,
    ACTION_PERSIST,
    LIVE_HELPER_NAME,
    PERSIST_HELPER_NAME,
    POLICY_FILENAME,
)

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGING_DIR = REPO_ROOT / "packaging"
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

_HAS_PACKAGING = PACKAGING_DIR.is_dir()
_HAS_WORKFLOWS = WORKFLOWS_DIR.is_dir()

_LIVE_HELPER_TARGET = f"/usr/libexec/edid-wizard/{LIVE_HELPER_NAME}"
_PERSIST_HELPER_TARGET = f"/usr/libexec/edid-wizard/{PERSIST_HELPER_NAME}"


# ---------------------------------------------------------------------------
# Always-present source metadata and Polkit/desktop generation invariants
# ---------------------------------------------------------------------------


class TestPyprojectAndPackagedArtifacts:
    def test_pyproject_urls_and_entry_points(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

        urls = data["project"]["urls"]
        for key in ("Homepage", "Repository", "Issues", "Changelog"):
            assert key in urls, f"Missing [project.urls].{key}"
            assert isinstance(urls[key], str) and urls[key].startswith("https://")
        assert urls["Homepage"] == "https://github.com/ordinarybob/edid-wizard"
        assert urls["Repository"] == "https://github.com/ordinarybob/edid-wizard"
        assert urls["Issues"] == "https://github.com/ordinarybob/edid-wizard/issues"
        assert urls["Changelog"] == "https://github.com/ordinarybob/edid-wizard/blob/main/CHANGELOG.md"

        assert data["project"]["scripts"]["edid-wizard"] == "edid_wizard.cli:main"
        gui_deps = data["project"]["optional-dependencies"]["gui"]
        assert any("flask" in dep.lower() for dep in gui_deps)

    def test_polkit_helper_and_policy_generation_matches_packaged_layout(self, tmp_path: Path) -> None:
        live_script = _polkit.render_helper_script("/usr/bin/python3", "live")
        persist_script = _polkit.render_helper_script("/usr/bin/python3", "persist")

        assert live_script.startswith("#!/bin/sh\n")
        assert "exec /usr/bin/python3 -I -m edid_wizard._polkit_helper live\n" in live_script
        assert persist_script.startswith("#!/bin/sh\n")
        assert "exec /usr/bin/python3 -I -m edid_wizard._polkit_helper persist\n" in persist_script

        policy_xml = _polkit.render_polkit_policy(_LIVE_HELPER_TARGET, _PERSIST_HELPER_TARGET)
        assert "\r" not in policy_xml
        root = ET.fromstring(policy_xml)
        assert root.tag == "policyconfig"

        actions = {action.attrib["id"]: action for action in root.findall("action")}
        assert set(actions) == {ACTION_LIVE, ACTION_PERSIST}

        live_exec = actions[ACTION_LIVE].find("annotate")
        persist_exec = actions[ACTION_PERSIST].find("annotate")
        assert live_exec is not None and live_exec.text == _LIVE_HELPER_TARGET
        assert persist_exec is not None and persist_exec.text == _PERSIST_HELPER_TARGET

        # Generated policy must satisfy the runtime validator directly.
        policy_file = tmp_path / POLICY_FILENAME
        policy_file.write_text(policy_xml, encoding="utf-8")
        policy_file.chmod(0o644)
        ok, reason = _polkit._check_policy_file(
            policy_file,
            Path(_LIVE_HELPER_TARGET),
            Path(_PERSIST_HELPER_TARGET),
        )
        assert ok is True and reason == "ok"

    def test_desktop_entry_and_icon_invariants(self) -> None:
        icon_path = REPO_ROOT / "edid_wizard" / "data" / "icon.svg"
        assert icon_path.is_file()
        icon_text = icon_path.read_text(encoding="utf-8")
        assert "<svg" in icon_text and "</svg>" in icon_text

        desktop_path = REPO_ROOT / "examples" / "edid-wizard.desktop"
        assert desktop_path.is_file()
        raw = desktop_path.read_bytes()
        assert b"\r" not in raw

        overrides = {
            "TryExec=": "TryExec=/usr/bin/edid-wizard",
            "Exec=": "Exec=/usr/bin/edid-wizard gui --port 0",
            "Icon=": "Icon=edid-wizard",
        }
        rewritten: list[str] = []
        for line in raw.decode("utf-8").splitlines():
            for prefix, replacement in overrides.items():
                if line.startswith(prefix):
                    rewritten.append(replacement)
                    break
            else:
                rewritten.append(line)

        for required in (
            "TryExec=/usr/bin/edid-wizard",
            "Exec=/usr/bin/edid-wizard gui --port 0",
            "Icon=edid-wizard",
            "Terminal=false",
            "Categories=Settings;HardwareSettings;",
        ):
            assert required in rewritten


# ---------------------------------------------------------------------------
# Distro packaging recipes (.deb, .rpm, Arch AUR)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _HAS_PACKAGING, reason="packaging/ directory not present in isolated source tree")
class TestPackagingRecipes:
    def test_all_packaging_files_present_pure_lf_and_no_pycache(self) -> None:
        expected_files = (
            PACKAGING_DIR / "build-deb.sh",
            PACKAGING_DIR / "build-rpm.sh",
            PACKAGING_DIR / "README.md",
            PACKAGING_DIR / "seal-arch.py",
            PACKAGING_DIR / "rpm" / "edid-wizard.spec",
            PACKAGING_DIR / "arch" / "PKGBUILD",
            PACKAGING_DIR / "arch" / ".SRCINFO",
        )
        for path in expected_files:
            assert path.is_file(), f"Missing packaging file: {path}"
            raw = path.read_bytes()
            assert b"\r" not in raw, f"CRLF line ending detected in {path}"
            raw.decode("utf-8")

        assert not list(PACKAGING_DIR.rglob("__pycache__"))
        assert not list(PACKAGING_DIR.rglob("*.pyc"))

    def test_versions_match_package_version(self) -> None:
        spec_text = (PACKAGING_DIR / "rpm" / "edid-wizard.spec").read_text(encoding="utf-8")
        spec_ver = re.search(r"^Version:\s*(\S+)\s*$", spec_text, re.MULTILINE)
        assert spec_ver is not None and spec_ver.group(1) == __version__

        pkgbuild_text = (PACKAGING_DIR / "arch" / "PKGBUILD").read_text(encoding="utf-8")
        pb_ver = re.search(r"^pkgver=(\S+)\s*$", pkgbuild_text, re.MULTILINE)
        assert pb_ver is not None and pb_ver.group(1) == __version__

        srcinfo_text = (PACKAGING_DIR / "arch" / ".SRCINFO").read_text(encoding="utf-8")
        si_ver = re.search(r"^\s*pkgver\s*=\s*(\S+)\s*$", srcinfo_text, re.MULTILINE)
        assert si_ver is not None and si_ver.group(1) == __version__
        expected_sdist_url_tail = f"v{__version__}/edid_wizard-{__version__}.tar.gz"
        assert expected_sdist_url_tail in srcinfo_text
        assert expected_sdist_url_tail in pkgbuild_text.replace("${pkgver}", __version__)

    def test_recipes_share_exact_polkit_desktop_icon_and_flask_contracts(self) -> None:
        deb_text = (PACKAGING_DIR / "build-deb.sh").read_text(encoding="utf-8")
        spec_text = (PACKAGING_DIR / "rpm" / "edid-wizard.spec").read_text(encoding="utf-8")
        pkgbuild_text = (PACKAGING_DIR / "arch" / "PKGBUILD").read_text(encoding="utf-8")
        srcinfo_text = (PACKAGING_DIR / "arch" / ".SRCINFO").read_text(encoding="utf-8")

        # All three build recipes invoke the runtime Polkit renderers and install identical targets.
        for label, text in (("build-deb.sh", deb_text), ("edid-wizard.spec", spec_text), ("PKGBUILD", pkgbuild_text)):
            assert POLICY_FILENAME in text, f"{label} missing policy filename {POLICY_FILENAME}"
            assert LIVE_HELPER_NAME in text, f"{label} missing {LIVE_HELPER_NAME}"
            assert PERSIST_HELPER_NAME in text, f"{label} missing {PERSIST_HELPER_NAME}"
            assert "render_helper_script" in text, f"{label} should generate helpers via render_helper_script"
            assert "render_polkit_policy" in text, f"{label} should generate policy via render_polkit_policy"
            assert "edid-wizard.svg" in text, f"{label} missing icon install edid-wizard.svg"
            assert "edid-wizard.desktop" in text, f"{label} missing desktop entry edid-wizard.desktop"

        assert _LIVE_HELPER_TARGET in deb_text and _PERSIST_HELPER_TARGET in deb_text
        assert _LIVE_HELPER_TARGET in pkgbuild_text and _PERSIST_HELPER_TARGET in pkgbuild_text
        assert _LIVE_HELPER_TARGET in spec_text and _PERSIST_HELPER_TARGET in spec_text
        assert "%{_libexecdir}" not in spec_text
        assert "%{python3}" in spec_text
        assert "/usr/bin/python3" not in spec_text

        # Runtime Flask dependency declared across all distro recipes.
        assert "python3-flask" in deb_text
        assert "python3-flask" in spec_text
        assert "python-flask" in pkgbuild_text
        assert "depends = python-flask" in srcinfo_text

    def test_rpm_spec_includes_pep427_wheel_fallback_for_older_setuptools(self) -> None:
        spec_text = (PACKAGING_DIR / "rpm" / "edid-wizard.spec").read_text(encoding="utf-8")

        # Checks setuptools >= 77.0.3 before invoking pip wheel and provides pure-stdlib PEP 427 fallback.
        assert "setuptools.__version__" in spec_text
        assert "(77, 0, 3)" in spec_text
        assert "Wheel-Version: 1.0" in spec_text
        assert "Metadata-Version: 2.4" in spec_text
        assert "zipfile.ZipFile" in spec_text
        assert "{dist_info}/RECORD" in spec_text
        assert "stat.S_ISLNK(mode)" in spec_text

    def test_build_rpm_rejects_unsafe_external_tarball_members(self, tmp_path: Path) -> None:
        rpm_script = (PACKAGING_DIR / "build-rpm.sh").read_text(encoding="utf-8")

        # Structural validation guards on external tarball repacking.
        for needle in (
            "member.issym() or member.islnk()",
            "member.linkname",
            'raw.startswith("/")',
            'any(part in ("", ".", "..") for part in parts)',
        ):
            assert needle in rpm_script, f"build-rpm.sh missing tarball guard: {needle}"

        # Behavioral verification of the embedded external-tarball validation/repack script.
        match = re.search(
            r'if \[ -n "\$SDIST_PATH" \]; then\s+python3 -I -B - "\$SDIST_PATH" "\$TARGET_SDIST" '
            r'"edid_wizard-\$\{VERSION\}" <<\'PY\'\n(.*?)\nPY',
            rpm_script,
            re.DOTALL,
        )
        assert match is not None, "Could not extract external tarball repack script from build-rpm.sh"
        repack_code = match.group(1)
        expected_root = f"edid_wizard-{__version__}"

        def run_repack(src_tar: Path, dst_tar: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-I", "-B", "-", str(src_tar), str(dst_tar), expected_root],
                input=repack_code,
                capture_output=True,
                text=True,
                timeout=15,
            )

        # Clean tarball repacks cleanly under the expected root.
        good_tar = tmp_path / "good.tar.gz"
        with tarfile.open(good_tar, "w:gz") as tf:
            root_info = tarfile.TarInfo("alt-root")
            root_info.type = tarfile.DIRTYPE
            tf.addfile(root_info)
            file_bytes = b"hello\n"
            file_info = tarfile.TarInfo("alt-root/README.md")
            file_info.size = len(file_bytes)
            tf.addfile(file_info, io.BytesIO(file_bytes))
        good_out = tmp_path / "good-out.tar.gz"
        good_res = run_repack(good_tar, good_out)
        assert good_res.returncode == 0, good_res.stderr
        with tarfile.open(good_out, "r:gz") as tf:
            assert f"{expected_root}/README.md" in tf.getnames()

        # Tarballs containing symlinks, hardlinks, `..`, or absolute paths are rejected.
        def build_bad_tar(name: str, bad_member: tarfile.TarInfo, payload: bytes | None = None) -> Path:
            tar_path = tmp_path / f"{name}.tar.gz"
            with tarfile.open(tar_path, "w:gz") as tf:
                root_info = tarfile.TarInfo(expected_root)
                root_info.type = tarfile.DIRTYPE
                tf.addfile(root_info)
                if payload is not None:
                    bad_member.size = len(payload)
                    tf.addfile(bad_member, io.BytesIO(payload))
                else:
                    tf.addfile(bad_member)
            return tar_path

        sym = tarfile.TarInfo(f"{expected_root}/link")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "/etc/passwd"

        lnk = tarfile.TarInfo(f"{expected_root}/hardlink")
        lnk.type = tarfile.LNKTYPE
        lnk.linkname = f"{expected_root}/README.md"

        dotdot = tarfile.TarInfo(f"{expected_root}/../escape.txt")
        abspath = tarfile.TarInfo("/etc/passwd")

        for label, member, payload in (
            ("symlink", sym, None),
            ("hardlink", lnk, None),
            ("dotdot", dotdot, b"x"),
            ("abspath", abspath, b"x"),
        ):
            bad_tar = build_bad_tar(label, member, payload)
            bad_out = tmp_path / f"{label}-out.tar.gz"
            res = run_repack(bad_tar, bad_out)
            assert res.returncode != 0, f"Expected build-rpm.sh repack to reject {label} member"
            assert not bad_out.exists()

    def test_arch_recipes_forbid_skip_and_seal_arch_round_trips(self, tmp_path: Path) -> None:
        pkgbuild_src = PACKAGING_DIR / "arch" / "PKGBUILD"
        srcinfo_src = PACKAGING_DIR / "arch" / ".SRCINFO"
        seal_script = PACKAGING_DIR / "seal-arch.py"
        assert seal_script.is_file()

        for path in (pkgbuild_src, srcinfo_src):
            text = path.read_text(encoding="utf-8")
            assert "SKIP" not in text, f"Unverified SKIP checksum present in {path}"

        sdist = tmp_path / f"edid_wizard-{__version__}.tar.gz"
        payload = b"edid-wizard-test-sdist\n"
        sdist.write_bytes(payload)
        expected_sha = hashlib.sha256(payload).hexdigest()

        pkgbuild_copy = tmp_path / "PKGBUILD"
        srcinfo_copy = tmp_path / ".SRCINFO"
        pkgbuild_copy.write_text(pkgbuild_src.read_text(encoding="utf-8"), encoding="utf-8")
        srcinfo_copy.write_text(srcinfo_src.read_text(encoding="utf-8"), encoding="utf-8")

        def run_seal(*extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(seal_script),
                    "--sdist",
                    str(sdist),
                    "--pkgbuild",
                    str(pkgbuild_copy),
                    "--srcinfo",
                    str(srcinfo_copy),
                    *extra,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )

        # Unsealed placeholder fails --check.
        pre_check = run_seal("--check")
        assert pre_check.returncode == 1

        # Sealing writes exact SHA-256 into both copies and passes --check.
        seal_res = run_seal()
        assert seal_res.returncode == 0, seal_res.stderr
        assert f"sha256sums=('{expected_sha}')" in pkgbuild_copy.read_text(encoding="utf-8")
        assert f"sha256sums = {expected_sha}" in srcinfo_copy.read_text(encoding="utf-8")
        post_check = run_seal("--check")
        assert post_check.returncode == 0, post_check.stderr

        # Corrupted digest or SKIP is rejected by --check.
        bad_text = pkgbuild_copy.read_text(encoding="utf-8").replace(expected_sha, "SKIP")
        pkgbuild_copy.write_text(bad_text, encoding="utf-8")
        skip_check = run_seal("--check")
        assert skip_check.returncode == 1 and "SKIP" in skip_check.stderr

        bad_hex = ("0" if expected_sha[0] != "0" else "1") + expected_sha[1:]
        pkgbuild_copy.write_text(bad_text.replace("SKIP", bad_hex), encoding="utf-8")
        mismatch_check = run_seal("--check")
        assert mismatch_check.returncode == 1 and "mismatch" in mismatch_check.stderr.lower()

    def test_shell_scripts_pass_bash_syntax_check(self) -> None:
        bash = shutil.which("bash")
        if os.name != "posix" or not bash:
            pytest.skip("POSIX bash not available")
        for script in (
            PACKAGING_DIR / "build-deb.sh",
            PACKAGING_DIR / "build-rpm.sh",
            PACKAGING_DIR / "arch" / "PKGBUILD",
        ):
            proc = subprocess.run(
                [bash, "-n", str(script)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert proc.returncode == 0, f"bash -n failed for {script}: {proc.stderr}"


# ---------------------------------------------------------------------------
# GitHub Actions CI and Release workflows
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _HAS_WORKFLOWS, reason=".github/workflows/ directory not present in isolated source tree")
class TestGithubWorkflows:
    def test_workflows_exist_lf_and_valid_yaml_structure(self) -> None:
        ci_path = WORKFLOWS_DIR / "ci.yml"
        rel_path = WORKFLOWS_DIR / "release.yml"
        assert ci_path.is_file() and rel_path.is_file()

        try:
            import yaml
        except ImportError:
            yaml = None

        for path in (ci_path, rel_path):
            raw = path.read_bytes()
            assert b"\r" not in raw, f"CRLF detected in {path}"
            text = raw.decode("utf-8")
            assert "\t" not in text, f"Tab indentation detected in YAML {path}"
            assert re.search(r"^name:\s+\S+", text, re.MULTILINE)
            assert re.search(r"^on:\s*$", text, re.MULTILINE)
            assert re.search(r"^jobs:\s*$", text, re.MULTILINE)
            if yaml is not None:
                parsed = yaml.safe_load(text)
                assert isinstance(parsed, dict) and isinstance(parsed.get("jobs"), dict)

        ci_text = ci_path.read_text(encoding="utf-8")
        for needle in (
            "ruff check",
            "mypy edid_wizard",
            "standards/check.py",
            "pytest",
            "python -m build",
            "packaging/build-deb.sh",
            _LIVE_HELPER_TARGET,
            _PERSIST_HELPER_TARGET,
            POLICY_FILENAME,
        ):
            assert needle in ci_text, f"ci.yml missing expected step/check: {needle}"

        rel_text = rel_path.read_text(encoding="utf-8")
        for needle in (
            "python -m build",
            "packaging/build-deb.sh",
            "packaging/build-rpm.sh",
            "packaging/seal-arch.py",
            "--check",
            "SHA256SUMS",
            "sha256sum -c SHA256SUMS",
        ):
            assert needle in rel_text, f"release.yml missing expected release step: {needle}"
