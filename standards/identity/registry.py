"""Rebuild summaries from local public registry exports. Reads files only, no network."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXPORTS = {
    "pnp": ("https://uefi.org/uefi-pnp-export", r"[A-Z]{3}", "PNP ID"),
    "oui": ("https://standards-oui.ieee.org/oui/oui.csv", r"[0-9A-F]{6}", "Assignment"),
    "cid": ("https://standards-oui.ieee.org/cid/cid.csv", r"[0-9A-F]{6}", "Assignment"),
    "mam": ("https://standards-oui.ieee.org/oui28/mam.csv", r"[0-9A-F]{7}", "Assignment"),
    "mas": ("https://standards-oui.ieee.org/oui36/oui36.csv", r"[0-9A-F]{9}", "Assignment"),
}
VENDORS = {"00001A", "000C03", "00D046", "90848B", "C45DD8"}


def summarize(folder: Path) -> dict:
    results = {}
    for name, (url, pattern, column) in EXPORTS.items():
        raw = (folder / (name + ".csv")).read_bytes()
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
        ids = [row[column] for row in rows]
        valid = sorted({value for value in ids if re.fullmatch(pattern, value)})
        if not valid:
            raise ValueError(f"{name} does not contain recognizable assignments")
        report = {
            "download": url,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "rows": len(rows),
            "distinct": len(set(ids)),
            "distinct_valid": len(valid),
            "valid_ids_sha256": hashlib.sha256(("\n".join(valid) + "\n").encode("ascii")).hexdigest(),
            "exceptional": sorted(set(ids) - set(valid)),
        }
        if name == "pnp":
            report["latest_approval"] = max(row["Approved On Date"] for row in rows)
            report["sentinel"] = "CID" in valid
        elif name == "oui":
            report["wire_examples"] = {
                row[column]: row["Organization Name"]
                for row in rows if row[column] in VENDORS
            }
        results[name] = report
    return results


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Run python3 -I -B registry.py EXPORT_DIRECTORY")
    known = json.loads((ROOT / "registries.json").read_bytes())
    result = summarize(Path(sys.argv[1]))
    if known != result:
        print(json.dumps(result, indent=2, sort_keys=True))
        raise SystemExit("Different registry exports. Review source and assignment changes before updating.")
    print("All five registry files, assignment sets and field examples match the recorded snapshot.")


if __name__ == "__main__":
    main()
