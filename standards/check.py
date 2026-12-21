"""Verify the standards inventory and exercise the app with independent wire vectors."""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import subprocess
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
FAMILIES = (
    "edid", "identity", "timing", "cta", "displayid", "audio", "color", "hdmi", "displayport", "vendor", "linux",
)
SOURCES = ["id", "authority", "designation", "edition", "title", "url", "access", "coverage"]
RULES = ["id", "source", "locator", "rule", "code", "check", "status", "supporting_sources"]
STATES = ("normative", "implementation", "partial", "unavailable")
DIGESTS = ROOT / "fingerprints.json"


def require(test: object, reason: str) -> None:
    if not test:
        raise ValueError(reason)


def read_csv(path: Path, columns: list[str]) -> dict[str, dict[str, str]]:
    records: dict[str, dict[str, str]] = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        require(reader.fieldnames == columns, f"Unexpected columns in {path}")
        for i, row in enumerate(reader, 2):
            require(None not in row and all(v and v.strip() for v in row.values()), f"Incomplete row in {path}:{i}")
            key = row["id"]
            require(key not in records, f"Repeated identifier {key} in {path}")
            records[key] = row
    require(records, f"Empty register {path}")
    return records


@cache
def probes(script: Path, *, tests: bool = False) -> set[str]:
    names = set()
    for node in ast.parse(script.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, ast.FunctionDef) and (not tests or node.name.startswith("test_")):
            names.add(node.name)
        elif tests and isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            names.update(
                f"{node.name}::{method.name}" for method in node.body
                if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")
            )
    return names


def inventory(folder: Path, source: Path) -> tuple[int, Counter[str]]:
    sources = read_csv(folder / "sources.csv", SOURCES)
    rules = read_csv(folder / "rules.csv", RULES)
    scripts = {"check.py": folder / "check.py"}
    scripts.update({f"../{family}/check.py": ROOT / family / "check.py" for family in FAMILIES})
    for key, entry in sources.items():
        url = urlsplit(entry["url"])
        require(url.scheme == "https" and url.hostname and not url.username, f"Expected public source URL for {key}")
    cited: set[str] = set()
    for key, row in rules.items():
        refs = [row["source"]]
        if row["supporting_sources"] != "none":
            refs.extend(row["supporting_sources"].split(";"))
        require(len(set(refs)) == len(refs), f"Repeated reference in {folder.name}/{key}")
        for ref in refs:
            require(ref in sources, f"Unknown reference {ref} in {folder.name}/{key}")
        cited.update(refs)
        require(row["status"] in STATES, f"Unknown status for {key}")
        code = row["code"]
        if code != "none":
            target = (source / code).resolve()
            require(target.is_relative_to(source) and target.is_file(), f"Missing code for {key}: {code}")
        test = row["check"]
        if test.startswith("tests/"):
            filename, has_name, function = test.partition("::")
            target = (ROOT.parent / filename).resolve()
            require(
                target.is_relative_to(ROOT.parent / "tests") and target.is_file(),
                f"Missing regression for {key}: {test}",
            )
            if has_name:
                require(function in probes(target, tests=True), f"Missing test for {key}: {test}")
        elif "#" in test or test.startswith(("check.py", "../")):
            script, _, probe = test.partition("#")
            require(script in scripts and probe in probes(scripts[script]), f"Missing probe for {key}: {test}")
        else:
            require(row["status"] in ("partial", "unavailable") and
                    (test == "none" or row["status"] == "unavailable" and "/" not in test and ".py" not in test),
                    f"Unchecked rule {key}")
    missing = sorted(sources.keys() - cited)
    require(not missing, f"Uncited {folder.name} sources: {', '.join(missing)}")
    return len(sources), Counter(row["status"] for row in rules.values())


def fingerprints() -> dict[str, str]:
    """Pin research data and checks. Normalize CRLF for cross-platform source copies."""
    hashes = {}
    for family in FAMILIES:
        directory = ROOT / family
        for name in ("README.md", "check.py", "sources.csv", "rules.csv"):
            require((directory / name).is_file(), f"Missing {family}/{name}")
        for p in sorted(directory.rglob("*")):
            if not p.is_file() or p.suffix not in {".md", ".csv", ".py", ".json"}:
                continue
            require(p.resolve() == p, f"Unsupported link in {family}")
            payload = p.read_bytes().replace(b"\r\n", b"\n")
            require(payload, f"Empty file {p}")
            hashes[p.relative_to(ROOT).as_posix()] = hashlib.sha256(payload).hexdigest()
    return hashes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", type=Path, nargs="?", default=ROOT.parent, help="Project root or installed package parent",
    )
    parser.add_argument("--record", action="store_true", help="Replace the data fingerprints after all probes pass")
    args = parser.parse_args()
    source = args.source.resolve()
    require(__debug__, "Run without -O")
    require((source / "edid_wizard/__init__.py").is_file(), f"No EDID Wizard package under {source}")
    hashes = fingerprints()
    if not args.record:
        known = json.loads(DIGESTS.read_bytes())
        changed = sorted(k for k in set(known) | set(hashes) if known.get(k) != hashes.get(k))
        require(not changed, "Review changed standards inputs: " + ", ".join(changed))
    totals: Counter[str] = Counter()
    count = 0
    for family in FAMILIES:
        directory = ROOT / family
        number, states = inventory(directory, source)
        count += number
        totals.update(states)
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(directory / "check.py"), str(source)],
                       check=True, cwd=source, stdin=subprocess.DEVNULL)
    require(hashes == fingerprints(), "Standards files changed during verification")
    if args.record:
        require(source == ROOT.parent, "Refresh only from a project checkout")
        require(DIGESTS.resolve() == DIGESTS, "Unexpected fingerprint location")
        DIGESTS.write_text(json.dumps(hashes, indent=2, sort_keys=True) + "\n", encoding="utf8", newline="\n")
    digest = hashlib.sha256(DIGESTS.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    print(f"Reference SHA-256 {digest}")
    breakdown = ", ".join(f"{totals[state]} {state}" for state in STATES)
    print(f"Verified {len(FAMILIES)} families and {len(hashes)} reference files. "
          f"{count} source records and {sum(totals.values())} rules ({breakdown}).")
    print("Partial or unavailable entries are scope disclosures. They do not count as conformance passes.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, csv.Error, subprocess.CalledProcessError) as error:
        sys.exit(f"Standards check failed: {error}")
