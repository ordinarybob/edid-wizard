"""Read-side directionality lock: project source never references the pentad.

Walks each scan root recursively and fails on any case-insensitive
occurrence of the token outside ALLOWED_READERS. No docstring exemption:
the donor lock's "non-docstring" leniency is dropped — the scan surface
must be clean of the token entirely.

ALLOWED_READERS is the design-named sanctioned governance reader, declared
as a path-keyed carve-out so the lock is widen-safe; it sits outside
today's scan roots, so the carve-out is declarative, not load-bearing.
"""

import os
from pathlib import Path

SCAN_ROOTS = ("edid_wizard", "scripts")
TOKEN = "pentad"
ALLOWED_READERS = {"tests/test_governance_check.py"}

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_no_pentad_token_in_scan_roots():
    token = TOKEN.lower()
    offenders = []
    for root_name in SCAN_ROOTS:
        root = _PROJECT_ROOT / root_name
        # w1-f12 hardening: a missing scan root must fail loud, never
        # pass vacuously (os.walk on a nonexistent path yields nothing).
        assert root.is_dir(), f"scan root missing: {root}"
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for filename in filenames:
                if filename.endswith(".pyc"):
                    continue
                path = Path(dirpath) / filename
                rel = path.relative_to(_PROJECT_ROOT).as_posix()
                if rel in ALLOWED_READERS:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                for lineno, line in enumerate(text.splitlines(), start=1):
                    count = line.lower().count(token)
                    if count:
                        offenders.extend([f"{rel}:{lineno}"] * count)
    assert not offenders, (
        "Read-side directionality lock: token "
        f"{TOKEN!r} found in scan roots:\n" + "\n".join(offenders)
    )
