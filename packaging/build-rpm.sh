#!/usr/bin/env bash
set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    cat <<'USAGE'
Usage: bash packaging/build-rpm.sh [SOURCE_DIR] [OUT_DIR] [SDIST_PATH]

Build a noarch RPM package for EDID Wizard using packaging/rpm/edid-wizard.spec.

Arguments:
  SOURCE_DIR  Source tree root (default: repository root)
  OUT_DIR     Output directory for the built .rpm (default: ./dist)
  SDIST_PATH  Optional path to edid_wizard-<ver>.tar.gz source archive
              (default: reuse OUT_DIR or SOURCE_DIR/dist, or pack offline)
USAGE
    exit 0
fi

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

SOURCE_DIR_ARG="${1:-$REPO_ROOT}"
OUT_DIR_ARG="${2:-./dist}"
SDIST_ARG="${3:-}"

if [ ! -d "$SOURCE_DIR_ARG" ]; then
    echo "Error: source directory not found: $SOURCE_DIR_ARG" >&2
    exit 1
fi
SOURCE_DIR=$(cd "$SOURCE_DIR_ARG" && pwd)

mkdir -p "$OUT_DIR_ARG"
OUT_DIR=$(cd "$OUT_DIR_ARG" && pwd)

SDIST_PATH=""
if [ -n "$SDIST_ARG" ]; then
    if [ ! -f "$SDIST_ARG" ]; then
        echo "Error: source tarball not found: $SDIST_ARG" >&2
        exit 1
    fi
    SDIST_PATH=$(cd "$(dirname "$SDIST_ARG")" && pwd)/$(basename "$SDIST_ARG")
fi

for tool in python3 rpmbuild; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "Error: required tool not found on PATH: $tool" >&2
        exit 1
    fi
done

SPEC_SRC="$SOURCE_DIR/packaging/rpm/edid-wizard.spec"
if [ ! -f "$SPEC_SRC" ]; then
    echo "Error: RPM spec file not found: $SPEC_SRC" >&2
    exit 1
fi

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

RPMBUILD_DIR="$WORK_DIR/rpmbuild"
mkdir -p \
    "$RPMBUILD_DIR/SOURCES" \
    "$RPMBUILD_DIR/SPECS" \
    "$RPMBUILD_DIR/RPMS" \
    "$RPMBUILD_DIR/BUILD" \
    "$RPMBUILD_DIR/SRPMS"

SDIST_NAME="edid_wizard-${VERSION}.tar.gz"
TARGET_SDIST="$RPMBUILD_DIR/SOURCES/$SDIST_NAME"

if [ -z "$SDIST_PATH" ]; then
    if [ -f "$OUT_DIR/$SDIST_NAME" ]; then
        SDIST_PATH="$OUT_DIR/$SDIST_NAME"
    elif [ -f "$SOURCE_DIR/dist/$SDIST_NAME" ]; then
        SDIST_PATH="$SOURCE_DIR/dist/$SDIST_NAME"
    fi
fi

if [ -n "$SDIST_PATH" ]; then
    python3 -I -B - "$SDIST_PATH" "$TARGET_SDIST" "edid_wizard-${VERSION}" <<'PY'
import pathlib
import shutil
import sys
import tarfile

src_archive = pathlib.Path(sys.argv[1])
dst_archive = pathlib.Path(sys.argv[2])
expected_root = sys.argv[3]

with open(src_archive, "rb") as raw_fh:
    is_gzip = raw_fh.read(2) == b"\x1f\x8b"

with tarfile.open(src_archive, "r:*") as tf:
    members = tf.getmembers()
    if not members:
        raise SystemExit(f"Empty source archive: {src_archive}")

    def validate_and_clean(member: tarfile.TarInfo) -> str:
        raw = member.name
        if not raw or raw.startswith("/") or "\\" in raw or "\x00" in raw:
            raise SystemExit(f"Unsafe archive member path: {raw!r}")
        if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
            raise SystemExit(
                f"Refusing unsupported archive member type ({member.type!r}): {raw!r}"
            )
        if member.linkname:
            raise SystemExit(f"Refusing archive member with link target: {raw!r}")
        if member.isfile() and raw.endswith("/"):
            raise SystemExit(f"Unsafe archive file path ending with '/': {raw!r}")
        cleaned = raw
        while cleaned.startswith("./"):
            cleaned = cleaned[2:]
        cleaned = cleaned.rstrip("/")
        if not cleaned or cleaned == ".":
            if member.isdir():
                return ""
            raise SystemExit(f"Unsafe archive member path: {raw!r}")
        parts = cleaned.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise SystemExit(f"Unsafe archive member path: {raw!r}")
        return cleaned

    cleaned_members: list[tuple[tarfile.TarInfo, str]] = []
    for member in members:
        cleaned_members.append((member, validate_and_clean(member)))

    roots = {cleaned.split("/", 1)[0] for _, cleaned in cleaned_members if cleaned}
    if len(roots) != 1:
        raise SystemExit(f"Expected a single root directory in {src_archive}, found: {sorted(roots)}")
    old_root = next(iter(roots))

    for member, cleaned in cleaned_members:
        if cleaned == old_root and not member.isdir():
            raise SystemExit(f"Archive root entry must be a directory: {member.name!r}")

    if (
        is_gzip
        and old_root == expected_root
        and all(
            cleaned and not member.name.startswith("./") and member.name != "."
            for member, cleaned in cleaned_members
        )
    ):
        shutil.copyfile(src_archive, dst_archive)
        raise SystemExit(0)

    with tarfile.open(dst_archive, "w:gz") as out:
        for member, cleaned in cleaned_members:
            if not cleaned:
                continue
            rel = cleaned[len(old_root):].lstrip("/")
            new_info = tarfile.TarInfo(name=f"{expected_root}/{rel}" if rel else expected_root)
            new_info.type = tarfile.REGTYPE if member.isfile() else tarfile.DIRTYPE
            new_info.mode = member.mode & 0o777
            new_info.size = member.size if member.isfile() else 0
            new_info.mtime = member.mtime
            if member.isfile():
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise SystemExit(f"Could not read archive member: {member.name}")
                out.addfile(new_info, extracted)
            else:
                out.addfile(new_info)
PY
else
    python3 -I -B - "$SOURCE_DIR" "$TARGET_SDIST" "edid_wizard-${VERSION}" <<'PY'
import pathlib
import sys
import tarfile

src = pathlib.Path(sys.argv[1])
dst_archive = pathlib.Path(sys.argv[2])
root_prefix = sys.argv[3]

files: list[pathlib.Path] = []
for top in ("pyproject.toml", "LICENSE", "README.md", "MANIFEST.in"):
    candidate = src / top
    if candidate.is_file():
        files.append(candidate)

desktop = src / "examples" / "edid-wizard.desktop"
if not desktop.is_file():
    raise SystemExit(f"Missing required desktop entry: {desktop}")
files.append(desktop)

for item in sorted((src / "edid_wizard").rglob("*")):
    if not item.is_file():
        continue
    rel_parts = item.relative_to(src).parts
    if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
        continue
    if item.suffix in (".pyc", ".pyo"):
        continue
    files.append(item)

with tarfile.open(dst_archive, "w:gz") as tf:
    for path in files:
        rel = path.relative_to(src).as_posix()
        tf.add(path, arcname=f"{root_prefix}/{rel}", recursive=False)
PY
fi

SPEC_DST="$RPMBUILD_DIR/SPECS/edid-wizard.spec"
cp "$SPEC_SRC" "$SPEC_DST"

python3 -I -B - "$SPEC_DST" "$VERSION" <<'PY'
import pathlib
import re
import sys

spec_path = pathlib.Path(sys.argv[1])
expected_version = sys.argv[2]
text = spec_path.read_text(encoding="utf-8")
match = re.search(r"^Version:\s*(\S+)\s*$", text, re.MULTILINE)
if not match:
    raise SystemExit(f"Missing Version field in {spec_path}")
if match.group(1) != expected_version:
    raise SystemExit(
        f"Spec Version ({match.group(1)}) does not match source __version__ ({expected_version})"
    )
PY

rpmbuild -bb --define "_topdir $RPMBUILD_DIR" "$SPEC_DST"

shopt -s nullglob
BUILT_RPMS=("$RPMBUILD_DIR/RPMS/noarch/edid-wizard-${VERSION}-1"*.noarch.rpm)
shopt -u nullglob

if [ "${#BUILT_RPMS[@]}" -eq 0 ]; then
    echo "Error: no built RPM found under $RPMBUILD_DIR/RPMS/noarch/" >&2
    exit 1
fi

for rpm_file in "${BUILT_RPMS[@]}"; do
    out_file="$OUT_DIR/$(basename "$rpm_file")"
    cp "$rpm_file" "$out_file"
    echo "Built $out_file"
done
