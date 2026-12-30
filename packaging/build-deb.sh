#!/usr/bin/env bash
set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    cat <<'USAGE'
Usage: bash packaging/build-deb.sh [SOURCE_DIR] [OUT_DIR] [WHEEL_PATH]

Build an arch-independent Debian/Ubuntu .deb package for EDID Wizard.
Works offline using only python3 and dpkg-deb.

Arguments:
  SOURCE_DIR  Source tree root (default: repository root)
  OUT_DIR     Output directory for the built .deb (default: ./dist)
  WHEEL_PATH  Optional path to edid_wizard-<ver>-py3-none-any.whl
              (default: reuse OUT_DIR or SOURCE_DIR/dist, or build offline)
USAGE
    exit 0
fi

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

SOURCE_DIR_ARG="${1:-$REPO_ROOT}"
OUT_DIR_ARG="${2:-./dist}"
WHEEL_ARG="${3:-}"

if [ ! -d "$SOURCE_DIR_ARG" ]; then
    echo "Error: source directory not found: $SOURCE_DIR_ARG" >&2
    exit 1
fi
SOURCE_DIR=$(cd "$SOURCE_DIR_ARG" && pwd)

mkdir -p "$OUT_DIR_ARG"
OUT_DIR=$(cd "$OUT_DIR_ARG" && pwd)

WHEEL_PATH=""
if [ -n "$WHEEL_ARG" ]; then
    if [ ! -f "$WHEEL_ARG" ]; then
        echo "Error: wheel not found: $WHEEL_ARG" >&2
        exit 1
    fi
    WHEEL_PATH=$(cd "$(dirname "$WHEEL_ARG")" && pwd)/$(basename "$WHEEL_ARG")
fi

for tool in python3 dpkg-deb; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "Error: required tool not found on PATH: $tool" >&2
        exit 1
    fi
done

WORK_DIR=$(mktemp -d)
cleanup() {
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

VERSION=$(python3 -I -B - "$SOURCE_DIR/edid_wizard/__init__.py" <<'PY'
import ast
import pathlib
import re
import sys

init_path = pathlib.Path(sys.argv[1])
tree = ast.parse(init_path.read_text(encoding="utf-8"))
for node in tree.body:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "__version__":
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    version = node.value.value.strip()
                    if not re.fullmatch(r"[0-9A-Za-z.+~-]+", version):
                        raise SystemExit(f"Unsupported version string: {version!r}")
                    print(version)
                    raise SystemExit(0)
raise SystemExit(f"Could not find __version__ in {init_path}")
PY
)

WHEEL_NAME="edid_wizard-${VERSION}-py3-none-any.whl"

if [ -z "$WHEEL_PATH" ]; then
    if [ -f "$OUT_DIR/$WHEEL_NAME" ]; then
        WHEEL_PATH="$OUT_DIR/$WHEEL_NAME"
    elif [ -f "$SOURCE_DIR/dist/$WHEEL_NAME" ]; then
        WHEEL_PATH="$SOURCE_DIR/dist/$WHEEL_NAME"
    else
        STAGE_SRC="$WORK_DIR/src"
        WHEEL_DIR="$WORK_DIR/wheelhouse"
        mkdir -p "$STAGE_SRC" "$WHEEL_DIR"

        python3 -I -B - "$SOURCE_DIR" "$STAGE_SRC" <<'PY'
import pathlib
import shutil
import sys

src = pathlib.Path(sys.argv[1])
dst = pathlib.Path(sys.argv[2])
ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".*")
shutil.copytree(src / "edid_wizard", dst / "edid_wizard", ignore=ignore)
for name in ("pyproject.toml", "LICENSE", "README.md"):
    candidate = src / name
    if candidate.is_file():
        shutil.copyfile(candidate, dst / name)
PY

        HAS_MODERN_SETUPTOOLS=0
        if python3 -B - <<'PY' >/dev/null 2>&1
import setuptools

parts = tuple(int(piece) for piece in setuptools.__version__.split(".")[:3] if piece.isdigit())
raise SystemExit(0 if parts >= (77, 0, 3) else 1)
PY
        then
            HAS_MODERN_SETUPTOOLS=1
        fi

        if [ "$HAS_MODERN_SETUPTOOLS" -eq 1 ] && python3 -B -c "import build" >/dev/null 2>&1; then
            python3 -B -m build --wheel --no-isolation --outdir "$WHEEL_DIR" "$STAGE_SRC" >/dev/null
        elif [ "$HAS_MODERN_SETUPTOOLS" -eq 1 ] && python3 -B -c "import pip" >/dev/null 2>&1; then
            python3 -B -m pip wheel --no-deps --no-build-isolation --no-cache-dir --wheel-dir "$WHEEL_DIR" "$STAGE_SRC" >/dev/null
        else
            # Pure-stdlib offline fallback for minimal containers with only python3 + dpkg-deb.
            python3 -I -B - "$STAGE_SRC" "$WHEEL_DIR/$WHEEL_NAME" "$VERSION" <<'PY'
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
    'Requires-Dist: flask>=3.1; extra == "gui"\n'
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

        WHEEL_PATH="$WHEEL_DIR/$WHEEL_NAME"
        if [ ! -f "$WHEEL_PATH" ]; then
            echo "Error: expected wheel was not built: $WHEEL_PATH" >&2
            exit 1
        fi
    fi
fi

STAGE="$WORK_DIR/pkg"
DIST_PACKAGES="$STAGE/usr/lib/python3/dist-packages"
LIBEXEC_DIR="$STAGE/usr/libexec/edid-wizard"
POLICY_DIR="$STAGE/usr/share/polkit-1/actions"
ICON_DIR="$STAGE/usr/share/icons/hicolor/scalable/apps"
DESKTOP_DIR="$STAGE/usr/share/applications"
DOC_DIR="$STAGE/usr/share/doc/edid-wizard"

mkdir -p \
    "$STAGE/DEBIAN" \
    "$STAGE/usr/bin" \
    "$DIST_PACKAGES" \
    "$LIBEXEC_DIR" \
    "$POLICY_DIR" \
    "$ICON_DIR" \
    "$DESKTOP_DIR" \
    "$DOC_DIR"

python3 -I -B - "$WHEEL_PATH" "$DIST_PACKAGES" "$VERSION" <<'PY'
import email.parser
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
        target = (dest / name).resolve()
        if dest not in target.parents:
            raise SystemExit(f"Wheel member escapes destination: {name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zf.read(info))

metadata_path = dest / f"edid_wizard-{expected_version}.dist-info" / "METADATA"
if not metadata_path.is_file():
    raise SystemExit(f"Missing wheel metadata: {metadata_path}")
meta = email.parser.BytesParser().parsebytes(metadata_path.read_bytes())
if meta.get("Version") != expected_version:
    raise SystemExit(
        f"Wheel version {meta.get('Version')!r} does not match source version {expected_version!r}"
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

cat > "$STAGE/usr/bin/edid-wizard" <<'EOF'
#!/usr/bin/python3
import sys
from edid_wizard.cli import main

if __name__ == "__main__":
    sys.exit(main())
EOF

python3 -I -B - \
    "$DIST_PACKAGES" \
    "$LIBEXEC_DIR/edid-wizard-live-helper" \
    "$LIBEXEC_DIR/edid-wizard-persist-helper" \
    "$POLICY_DIR/io.github.ordinarybob.edid-wizard.policy" <<'PY'
import pathlib
import sys

dist_packages, live_out, persist_out, policy_out = sys.argv[1:5]
sys.path.insert(0, dist_packages)

from edid_wizard._polkit import render_helper_script, render_polkit_policy

live_target = "/usr/libexec/edid-wizard/edid-wizard-live-helper"
persist_target = "/usr/libexec/edid-wizard/edid-wizard-persist-helper"

pathlib.Path(live_out).write_text(
    render_helper_script("/usr/bin/python3", "live"),
    encoding="utf-8",
)
pathlib.Path(persist_out).write_text(
    render_helper_script("/usr/bin/python3", "persist"),
    encoding="utf-8",
)
pathlib.Path(policy_out).write_text(
    render_polkit_policy(live_target, persist_target),
    encoding="utf-8",
)
PY

cp "$DIST_PACKAGES/edid_wizard/data/icon.svg" "$ICON_DIR/edid-wizard.svg"

python3 -I -B - \
    "$SOURCE_DIR/examples/edid-wizard.desktop" \
    "$DESKTOP_DIR/edid-wizard.desktop" <<'PY'
import pathlib
import sys

src = pathlib.Path(sys.argv[1])
dst = pathlib.Path(sys.argv[2])

overrides = {
    "TryExec=": "TryExec=/usr/bin/edid-wizard",
    "Exec=": "Exec=/usr/bin/edid-wizard gui --port 0",
    "Icon=": "Icon=edid-wizard",
}

lines: list[str] = []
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

if [ -f "$SOURCE_DIR/LICENSE" ]; then
    cp "$SOURCE_DIR/LICENSE" "$DOC_DIR/copyright"
elif [ -f "$DIST_PACKAGES/edid_wizard-${VERSION}.dist-info/licenses/LICENSE" ]; then
    cp "$DIST_PACKAGES/edid_wizard-${VERSION}.dist-info/licenses/LICENSE" "$DOC_DIR/copyright"
else
    echo "Error: LICENSE file not found in source tree or wheel." >&2
    exit 1
fi

INSTALLED_SIZE_KB=$(du -sk "$STAGE/usr" | awk '{print $1}')

cat > "$STAGE/DEBIAN/control" <<EOF
Package: edid-wizard
Version: ${VERSION}-1
Section: admin
Priority: optional
Architecture: all
Maintainer: edid-wizard contributors <edid-wizard@users.noreply.github.com>
Installed-Size: ${INSTALLED_SIZE_KB}
Depends: python3 (>= 3.10), python3-flask (>= 3.0)
Recommends: pkexec, polkitd | policykit-1
Homepage: https://github.com/ordinarybob/edid-wizard
Description: Inspect and edit EDIDs and manage display overrides on Linux
 EDID Wizard inspects, validates, and edits display EDID binaries and
 manages temporary and persistent display overrides on Linux via a CLI
 and local web editor.
 .
 Includes scoped Polkit policy and helper wrappers for one-click
 desktop authentication.
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e

if [ "$1" = "configure" ]; then
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
    fi
fi

exit 0
EOF

cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e

case "$1" in
    remove|purge)
        if [ -d /usr/lib/python3/dist-packages/edid_wizard ]; then
            find /usr/lib/python3/dist-packages/edid_wizard -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
            find /usr/lib/python3/dist-packages/edid_wizard -depth -type d -empty -delete 2>/dev/null || true
        fi
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
        fi
        if command -v gtk-update-icon-cache >/dev/null 2>&1; then
            gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
        fi
        ;;
esac

exit 0
EOF

find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -exec chmod 0644 {} +
chmod 0755 \
    "$STAGE/usr/bin/edid-wizard" \
    "$LIBEXEC_DIR/edid-wizard-live-helper" \
    "$LIBEXEC_DIR/edid-wizard-persist-helper" \
    "$STAGE/DEBIAN/postinst" \
    "$STAGE/DEBIAN/postrm"
chmod -R go-w "$STAGE"

DEB_PATH="$OUT_DIR/edid-wizard_${VERSION}-1_all.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB_PATH"
echo "Built $DEB_PATH"
