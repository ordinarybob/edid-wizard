Name:           edid-wizard
Version:        0.8.0
Release:        1%{?dist}
Summary:        Inspect and edit EDIDs and manage display overrides on Linux

License:        MIT
URL:            https://github.com/ordinarybob/edid-wizard
Source0:        edid_wizard-%{version}.tar.gz

BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel

Requires:       python3 >= 3.10
Requires:       python3-flask >= 3.0
Recommends:     polkit

%description
EDID Wizard inspects, validates, and edits display EDID binaries and manages
temporary and persistent display overrides on Linux via a command-line
interface and a local web editor.

Includes scoped Polkit policy and root-owned helper wrappers for one-click
desktop authentication.

%prep
%setup -q -n edid_wizard-%{version}

%build
mkdir -p _wheelhouse
HAS_MODERN_SETUPTOOLS=0
if %{python3} -B - <<'PY' >/dev/null 2>&1
import setuptools

parts = tuple(int(piece) for piece in setuptools.__version__.split(".")[:3] if piece.isdigit())
raise SystemExit(0 if parts >= (77, 0, 3) else 1)
PY
then
    HAS_MODERN_SETUPTOOLS=1
fi

if [ "$HAS_MODERN_SETUPTOOLS" -eq 1 ] && %{python3} -B -c "import pip" >/dev/null 2>&1; then
    %{python3} -B -m pip wheel \
        --no-deps \
        --no-build-isolation \
        --no-cache-dir \
        --wheel-dir _wheelhouse \
        .
else
    # Pure-stdlib PEP 427 offline wheel builder for distros with setuptools < 77.0.3
    # (e.g. Fedora 42's 74.x, RHEL 9/10, openSUSE Leap) lacking PEP 639 support.
    %{python3} -I -B - . "_wheelhouse/edid_wizard-%{version}-py3-none-any.whl" "%{version}" <<'PY'
import base64
import hashlib
import pathlib
import sys
import zipfile

src = pathlib.Path(sys.argv[1])
whl_path = pathlib.Path(sys.argv[2])
version = sys.argv[3]
dist_info = f"edid_wizard-{version}.dist-info"


def include_pkg_file(rel: str) -> bool:
    if rel.endswith(".py"):
        return True
    if rel == "edid_wizard/py.typed":
        return True
    if rel.startswith("edid_wizard/data/") and rel.endswith(".svg") and rel.count("/") == 2:
        return True
    if rel.startswith("edid_wizard/web/templates/") and rel.endswith(".html"):
        return True
    if rel.startswith("edid_wizard/web/static/") and (
        rel.endswith(".js") or rel.endswith(".css") or rel == "edid_wizard/web/static/strings.json"
    ):
        return True
    return False


pkg_files = sorted(
    p for p in (src / "edid_wizard").rglob("*")
    if p.is_file()
    and not any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(src).parts)
    and include_pkg_file(p.relative_to(src).as_posix())
)

readme = (src / "README.md").read_text(encoding="utf-8") if (src / "README.md").is_file() else ""
license_bytes = (src / "LICENSE").read_bytes()

metadata = (
    "Metadata-Version: 2.4\n"
    "Name: edid-wizard\n"
    f"Version: {version}\n"
    "Summary: Inspect and edit EDIDs and manage display overrides on Linux\n"
    "Author: edid-wizard contributors\n"
    "License-Expression: MIT\n"
    "License-File: LICENSE\n"
    "Project-URL: Homepage, https://github.com/ordinarybob/edid-wizard\n"
    "Project-URL: Repository, https://github.com/ordinarybob/edid-wizard\n"
    "Project-URL: Issues, https://github.com/ordinarybob/edid-wizard/issues\n"
    "Project-URL: Changelog, https://github.com/ordinarybob/edid-wizard/blob/main/CHANGELOG.md\n"
    "Requires-Python: >=3.10\n"
    "Description-Content-Type: text/markdown\n"
    "Provides-Extra: gui\n"
    'Requires-Dist: flask>=3.0; extra == "gui"\n'
    "\n"
    + readme
).encode("utf-8")

wheel_meta = (
    "Wheel-Version: 1.0\n"
    "Generator: edid-wizard-packaging\n"
    "Root-Is-Purelib: true\n"
    "Tag: py3-none-any\n"
).encode("utf-8")

entry_points = b"[console_scripts]\nedid-wizard = edid_wizard.cli:main\n"
top_level = b"edid_wizard\n"

entries: list[tuple[str, bytes]] = []
for path in pkg_files:
    entries.append((path.relative_to(src).as_posix(), path.read_bytes()))
entries.extend([
    (f"{dist_info}/METADATA", metadata),
    (f"{dist_info}/WHEEL", wheel_meta),
    (f"{dist_info}/entry_points.txt", entry_points),
    (f"{dist_info}/top_level.txt", top_level),
    (f"{dist_info}/licenses/LICENSE", license_bytes),
])

whl_path.parent.mkdir(parents=True, exist_ok=True)
record_lines: list[str] = []
with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for arcname, payload in entries:
        zf.writestr(arcname, payload)
        digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode("ascii")
        record_lines.append(f"{arcname},sha256={digest},{len(payload)}")
    record_name = f"{dist_info}/RECORD"
    record_lines.append(f"{record_name},,")
    zf.writestr(record_name, ("\n".join(record_lines) + "\n").encode("utf-8"))
PY
fi
test -f "_wheelhouse/edid_wizard-%{version}-py3-none-any.whl"

%install
install -d -m 0755 \
    %{buildroot}%{_bindir} \
    %{buildroot}%{python3_sitelib} \
    %{buildroot}/usr/libexec/edid-wizard \
    %{buildroot}%{_datadir}/polkit-1/actions \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps \
    %{buildroot}%{_datadir}/applications

%{python3} -I -B - \
    "_wheelhouse/edid_wizard-%{version}-py3-none-any.whl" \
    "%{buildroot}%{python3_sitelib}" \
    "%{version}" <<'PY'
import email.parser
import os
import pathlib
import stat
import sys
import zipfile

wheel_path = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2]).resolve()
expected_version = sys.argv[3]
dist_info_prefix = f"edid_wizard-{expected_version}.dist-info/"

with zipfile.ZipFile(wheel_path, "r") as zf:
    for info in zf.infolist():
        name = info.filename
        if not name or name.endswith("/"):
            continue
        if name.startswith("/") or "\\" in name:
            raise SystemExit(f"Unsafe wheel member path: {name!r}")
        parts = pathlib.PurePosixPath(name).parts
        if any(part in ("", ".", "..") for part in parts):
            raise SystemExit(f"Unsafe wheel member path: {name!r}")
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise SystemExit(f"Refusing symlink inside wheel: {name!r}")
        if not (name.startswith("edid_wizard/") or name.startswith(dist_info_prefix)):
            continue
        if "__pycache__" in parts or name.endswith((".pyc", ".pyo")):
            continue
        if name == f"{dist_info_prefix}direct_url.json":
            continue
        target = (dest / name).resolve()
        if dest not in target.parents:
            raise SystemExit(f"Wheel member escapes destination: {name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zf.read(info))
        os.chmod(target, 0o644)

for subdir_name in ("edid_wizard", f"edid_wizard-{expected_version}.dist-info"):
    subdir = dest / subdir_name
    if subdir.is_dir():
        os.chmod(subdir, 0o755)
        for root, dirs, _files in os.walk(subdir):
            for dirname in dirs:
                os.chmod(pathlib.Path(root) / dirname, 0o755)

metadata_path = dest / f"edid_wizard-{expected_version}.dist-info" / "METADATA"
if not metadata_path.is_file():
    raise SystemExit(f"Missing wheel metadata: {metadata_path}")
meta = email.parser.BytesParser().parsebytes(metadata_path.read_bytes())
if meta.get("Version") != expected_version:
    raise SystemExit(
        f"Wheel version {meta.get('Version')!r} does not match expected version {expected_version!r}"
    )

for required in (
    "edid_wizard/__init__.py",
    "edid_wizard/py.typed",
    "edid_wizard/data/icon.svg",
    "edid_wizard/web/static/strings.json",
):
    if not (dest / required).is_file():
        raise SystemExit(f"Missing expected package file from wheel: {required}")
PY

cat > %{buildroot}%{_bindir}/edid-wizard <<EOF
#!%{python3}
import sys
from edid_wizard.cli import main

if __name__ == "__main__":
    sys.exit(main())
EOF
chmod 0755 %{buildroot}%{_bindir}/edid-wizard

%{python3} -I -B - \
    "%{buildroot}%{python3_sitelib}" \
    "%{python3}" \
    "%{buildroot}/usr/libexec/edid-wizard/edid-wizard-live-helper" \
    "%{buildroot}/usr/libexec/edid-wizard/edid-wizard-persist-helper" \
    "%{buildroot}%{_datadir}/polkit-1/actions/io.github.ordinarybob.edid-wizard.policy" \
    "/usr/libexec/edid-wizard/edid-wizard-live-helper" \
    "/usr/libexec/edid-wizard/edid-wizard-persist-helper" <<'PY'
import pathlib
import sys

(
    sitelib,
    python_exec,
    live_out,
    persist_out,
    policy_out,
    live_target,
    persist_target,
) = sys.argv[1:8]
sys.path.insert(0, sitelib)

from edid_wizard._polkit import render_helper_script, render_polkit_policy

pathlib.Path(live_out).write_text(
    render_helper_script(python_exec, "live"),
    encoding="utf-8",
)
pathlib.Path(persist_out).write_text(
    render_helper_script(python_exec, "persist"),
    encoding="utf-8",
)
pathlib.Path(policy_out).write_text(
    render_polkit_policy(live_target, persist_target),
    encoding="utf-8",
)
PY
chmod 0755 \
    %{buildroot}/usr/libexec/edid-wizard/edid-wizard-live-helper \
    %{buildroot}/usr/libexec/edid-wizard/edid-wizard-persist-helper
chmod 0644 \
    %{buildroot}%{_datadir}/polkit-1/actions/io.github.ordinarybob.edid-wizard.policy

install -p -m 0644 \
    %{buildroot}%{python3_sitelib}/edid_wizard/data/icon.svg \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/edid-wizard.svg

%{python3} -I -B - \
    examples/edid-wizard.desktop \
    "%{buildroot}%{_datadir}/applications/edid-wizard.desktop" <<'PY'
import pathlib
import sys

src = pathlib.Path(sys.argv[1])
dst = pathlib.Path(sys.argv[2])

overrides = {
    "TryExec=": "TryExec=/usr/bin/edid-wizard",
    "Exec=": "Exec=/usr/bin/edid-wizard gui --port 0",
    "Icon=": "Icon=edid-wizard",
}

lines = []
for raw_line in src.read_text(encoding="utf-8").splitlines():
    replaced = False
    for prefix, value in overrides.items():
        if raw_line.startswith(prefix):
            lines.append(value)
            replaced = True
            break
    if not replaced:
        lines.append(raw_line)

for required in (
    "TryExec=/usr/bin/edid-wizard",
    "Exec=/usr/bin/edid-wizard gui --port 0",
    "Icon=edid-wizard",
    "Terminal=false",
    "Categories=Settings;HardwareSettings;",
):
    if required not in lines:
        raise SystemExit(f"Missing expected desktop entry field: {required}")

dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
chmod 0644 %{buildroot}%{_datadir}/applications/edid-wizard.desktop

%files
%license LICENSE
%doc README.md
%attr(0755,root,root) %{_bindir}/edid-wizard
%{python3_sitelib}/edid_wizard/
%{python3_sitelib}/edid_wizard-%{version}.dist-info/
%dir %attr(0755,root,root) /usr/libexec/edid-wizard
%attr(0755,root,root) /usr/libexec/edid-wizard/edid-wizard-live-helper
%attr(0755,root,root) /usr/libexec/edid-wizard/edid-wizard-persist-helper
%attr(0644,root,root) %{_datadir}/polkit-1/actions/io.github.ordinarybob.edid-wizard.policy
%attr(0644,root,root) %{_datadir}/icons/hicolor/scalable/apps/edid-wizard.svg
%attr(0644,root,root) %{_datadir}/applications/edid-wizard.desktop

%changelog
* Sat Jan 02 2027 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.8.0-1
- Add bottleneck diagnostics (Diagnose limits and edid-wizard diagnose)
- Add DisplayPort & DisplayID, Blanking & idle power, Audio & passthrough, and Guided limit ladder Quick Fix cards
- Upgrade VRR, Color depth & RGB, and HDR & colorimetry into two-way probing wizards
- Add opt-in live-trial desktop mode switching, visual checks, Probe log, and privilege/rollback hardening

* Thu Dec 31 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.7.1-1
- Automatically shut down browser-launched GUI server after the last tab closes
- Keep reloads, multi-tab sessions, background tabs, active trials, and --no-browser sessions safe

* Thu Dec 31 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.7.0-1
- Add opt-in experimental hardware probing (--allow-experimental and web confirmation)
- Add Quick Fix cards for Push higher refresh rate and HDMI link & DSC tuning
- Eliminate desktop-launch login flash and polish Polkit status and installation review flow

* Thu Dec 31 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.6.1-1
- Fix live EDID override activation and rollback on AMD GPUs (amdgpu)
- Detect Ubuntu dracut update-initramfs compatibility wrappers and select dracut
- Enforce 10-second recovery boot menu floor across GRUB, systemd-boot/UKI, Limine, and rEFInd
- Include sealed PKGBUILD in SHA256SUMS and polish UI wording and documentation

* Wed Dec 30 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.6.0-1
- Redesign Quick fix workspace with single-row header, inline guided editors, and live previews
- Unify Expert mode into Organizer with collapsible Inspector and Hex Dump panes and Undo
- Improve validation clarity, HDMI 2.1 link checks, nominal ±0.5 Hz refresh matching, and CLI ergonomics
- Harden display recovery messaging, Polkit refusal handling, and release Arch checksum sealing

* Mon Dec 28 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.5.2-1
- Fix Firefox blocking requests from the local web editor (read, edit, export, stop server)
- Make Quick fix and Expert switching unmistakable and add a Back to Quick fix button inside Expert mode
- Order and auto-select connected displays before disconnected ports and clarify empty-port messages
- Update login, error, and session copy so desktop-icon launches make sense without a terminal

* Sun Dec 27 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.5.1-1
- Consistent 10-second visible recovery boot menu across all supported bootloaders

* Sun Dec 27 2026 edid-wizard contributors <edid-wizard@users.noreply.github.com> - 0.5.0-1
- Initial distro-native RPM package for EDID Wizard 0.5.0 with scoped Polkit helpers and desktop launcher
