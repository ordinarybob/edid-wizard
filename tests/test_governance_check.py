"""Regression tests for project-local governance_check.py behavior."""

from __future__ import annotations

import ast
import glob
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from importlib import import_module
from pathlib import Path

import pytest

if not (Path(__file__).resolve().parents[1] / "govcheck" / "api.py").is_file():
    pytest.skip("Optional maintenance suite requires this checkout's govcheck/api.py", allow_module_level=True)


governance_check = import_module("governance_check")


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_artifact_sharing_excludes_own_exports(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    shared = tmp_path / "shared-governance"

    _write(
        pentad / "handoff" / "Handoff.md",
        f"""# HANDOFF

## Environment

- **Shared artifacts:** {shared}
  - auto_export: true
  - auto_import: true
""",
    )
    _write(
        pentad / "state" / "State.md",
        """# STATE

## Carry-Forward

| Field | Value |
|---|---|
| Last session | Session 18 (2026-03-19) |
| Date | 2026-03-19 |
| Exported through | S17 |
""",
    )
    _write(
        shared / "manifest.md",
        """# Shared Artifact Manifest

| Artifact | Category | Project | Exported | Source Session | Slug | Status |
|----------|----------|---------|----------|----------------|------|--------|
| Own Export | discovery | edid-wizard | 2026-03-19 | edid-wizard-S18 | own | OK |
| New External | discovery | veritas | 2026-03-19 | S72 | new-external | OK |
| Old External | discovery | veritas | 2026-03-18 | S71 | old-external | OK |
""",
    )

    results = governance_check.check_artifact_sharing(str(pentad))

    assert any("1 new shared artifact" in item for item in results)


def test_doc_sync_skips_external_source_for_adopter(tmp_path):
    project_root = tmp_path / "adopter"
    source_root = tmp_path / "source"
    veritas = source_root / "src" / "Veritas.md"
    _write(veritas, "# Veritas\n")

    results = governance_check.check_doc_sync(
        str(project_root), str(veritas), self_adopted=False
    )

    assert results == [
        "INFO [doc-sync]: adopter project uses external "
        "Veritas source — supporting docs sync skipped"
    ]


def test_handoff_embedded_metrics_detects_code_block_mismatch(tmp_path):
    pentad = tmp_path / "pentad"
    _write(
        pentad / "state" / "State.md",
        """# STATE

## Metrics

| Metric | Value | Source |
|---|---|---|
| Dataclasses | 33 in parser/models.py | verified |
| Modifier functions | 41 | verified |
| Test status | 1927 passed, 8 skipped | verified |
| Test lines | ~19,283 lines across 26 test files | verified |
""",
    )
    _write(
        pentad / "handoff" / "Handoff.md",
        """# HANDOFF

## Current Architecture

```
edid_wizard/parser/models.py  # 19 dataclasses
edid_wizard/modifier/__init__.py  # Re-exports (41 public functions)
tests/  # 26 test files, 1927 passing
```
""",
    )

    results = governance_check.check_handoff_embedded_metrics(str(pentad))

    assert any("dataclasses states 19" in item for item in results)


def test_pattern_sweep_detects_relative_pentad_dirname(tmp_path):
    project_root = tmp_path / "project"
    pentad = project_root / "pentad"
    bad_pattern = (
        "project_root = os.path.dirname("
        + "pentad_dir.rstrip('/'))\n"
    )
    _write(
        project_root / "governance_check.py",
        bad_pattern,
    )

    results = governance_check.check_governance_pattern_sweep(
        str(pentad), str(project_root)
    )

    assert any("relative pentad_dir dirname" in item for item in results)


def test_pattern_sweep_accepts_abspath_pentad_dirname(tmp_path):
    project_root = tmp_path / "project"
    pentad = project_root / "pentad"
    _write(
        project_root / "governance_check.py",
        "project_root = os.path.dirname("
        "os.path.abspath(pentad_dir.rstrip('/')))\n",
    )

    results = governance_check.check_governance_pattern_sweep(
        str(pentad), str(project_root)
    )

    assert results == [
        "PASS [pattern-sweep]: governance patch patterns clear"
    ]


def test_pattern_sweep_detects_double_dirname_without_abspath(tmp_path):
    project_root = tmp_path / "project"
    pentad = project_root / "pentad"
    _write(
        project_root / "governance_check.py",
        "root = os.path.dirname(os.path." "dirname(some_dir))\n",
    )

    results = governance_check.check_governance_pattern_sweep(
        str(pentad), str(project_root)
    )

    assert any(
        "double dirname without abspath" in item for item in results
    )


def test_pattern_sweep_accepts_double_dirname_with_abspath(tmp_path):
    project_root = tmp_path / "project"
    pentad = project_root / "pentad"
    _write(
        project_root / "governance_check.py",
        "root = os.path.dirname("
        "os.path.dirname(os.path.abspath(some_dir)))\n",
    )

    results = governance_check.check_governance_pattern_sweep(
        str(pentad), str(project_root)
    )

    assert results == [
        "PASS [pattern-sweep]: governance patch patterns clear"
    ]


def test_pattern_sweep_detects_join_without_rstrip_in_compare(tmp_path):
    project_root = tmp_path / "project"
    pentad = project_root / "pentad"
    _write(
        project_root / "governance_check.py",
        "if os.path." "join(a, b) == target:\n    pass\n",
    )

    results = governance_check.check_governance_pattern_sweep(
        str(pentad), str(project_root)
    )

    assert any(
        "join result compared without rstrip/normpath" in item
        for item in results
    )


def test_pattern_sweep_accepts_join_used_without_comparison(tmp_path):
    project_root = tmp_path / "project"
    pentad = project_root / "pentad"
    _write(
        project_root / "governance_check.py",
        "path = os.path.join(a, b)\n"
        "if os.path.normpath(os.path.join(a, b)) == target:\n"
        "    pass\n",
    )

    results = governance_check.check_governance_pattern_sweep(
        str(pentad), str(project_root)
    )

    assert results == [
        "PASS [pattern-sweep]: governance patch patterns clear"
    ]


# ---------------------------------------------------------
# check_mutation_leak tests
# ---------------------------------------------------------


def _init_repo_with_file(repo_root, rel_path, original):
    """Initialize a git repo, commit `original` at rel_path,
    and return the absolute path to the file (uncommitted
    changes can be applied by the caller)."""
    repo_root.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        cwd=repo_root, check=True, env=env,
    )
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=repo_root, check=True, env=env,
    )
    file_path = repo_root / rel_path
    _write(file_path, original)
    subprocess.run(
        ["git", "add", str(rel_path)],
        cwd=repo_root, check=True, env=env,
    )
    subprocess.run(
        ["git", "commit", "-q", "-m", "init"],
        cwd=repo_root, check=True, env=env,
    )
    return file_path


def test_mutation_leak_detects_lte_to_gt(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    f = _init_repo_with_file(
        repo, "edid_wizard/foo.py",
        "def f(x):\n    return x <= 10\n",
    )
    f.write_text("def f(x):\n    return x > 10\n")

    results = governance_check.check_mutation_leak(str(repo))

    assert any(
        "mutation-leak" in r and "'<=' → '>'" in r
        for r in results
    ), results
    assert any("edid_wizard/foo.py" in r for r in results)


def test_mutation_leak_detects_rshift_to_pow(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    f = _init_repo_with_file(
        repo, "edid_wizard/dtd.py",
        "def shift(v):\n    return v >> 4\n",
    )
    f.write_text("def shift(v):\n    return v ** 4\n")

    results = governance_check.check_mutation_leak(str(repo))

    assert any(
        "mutation-leak" in r and "'>>' → '**'" in r
        for r in results
    ), results


def test_mutation_leak_detects_true_false(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    f = _init_repo_with_file(
        repo, "edid_wizard/flags.py",
        "ENABLED = True\n",
    )
    f.write_text("ENABLED = False\n")

    results = governance_check.check_mutation_leak(str(repo))

    assert any(
        "mutation-leak" in r and "'True' → 'False'" in r
        for r in results
    ), results


def test_mutation_leak_skips_legitimate_change(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    f = _init_repo_with_file(
        repo, "edid_wizard/foo.py",
        "def f():\n    return 1\n",
    )
    # Add a brand-new line — not an operator swap.
    f.write_text(
        "def f():\n"
        "    new_var = 'hello world'\n"
        "    return 1\n"
    )

    results = governance_check.check_mutation_leak(str(repo))

    assert results == [], results


def test_mutation_leak_skips_non_edid_wizard_path(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    f = _init_repo_with_file(
        repo, "governance_check.py",
        "def f(x):\n    return x <= 10\n",
    )
    f.write_text("def f(x):\n    return x > 10\n")

    results = governance_check.check_mutation_leak(str(repo))

    assert results == [], results


def test_mutation_leak_handles_empty_diff(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    _init_repo_with_file(
        repo, "edid_wizard/foo.py",
        "def f(x):\n    return x <= 10\n",
    )
    # No modifications.

    results = governance_check.check_mutation_leak(str(repo))

    assert results == [], results


def test_mutation_leak_no_git_returns_empty(tmp_path):
    # Plain directory, not a git repo.
    results = governance_check.check_mutation_leak(str(tmp_path))
    assert results == []


# --- R-S23-AUDIT-GAP-1: cross-module shared mutable-state -----------------

def _synth_static_tree(project_root, app_js_body, wizard_js_body,
                       wizard_name="custom_resolution.js"):
    """Lay out the minimum static/ + wizards/ tree the cross-module
    check expects, anchored under the supplied project_root."""
    static_dir = (
        project_root / "edid_wizard" / "web" / "static"
    )
    wizards_dir = static_dir / "wizards"
    _write(static_dir / "app.js", app_js_body)
    _write(wizards_dir / wizard_name, wizard_js_body)


def test_cross_module_state_pass_when_all_declared(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    app_js = (
        '"use strict";\n'
        "window.currentData = null;\n"
        "window.originalHex = null;\n"
        "window.modifiedHex = null;\n"
        "\n"
        "function loadConnectors() { return null; }\n"
    )
    wizard_js = (
        "(function () {\n"
        "    var cd = window.currentData;\n"
        "    window.modifiedHex = '00';\n"
        "    if (window.originalHex) { return; }\n"
        "})();\n"
    )
    _synth_static_tree(project_root, app_js, wizard_js)

    results = governance_check.check_cross_module_state_contracts(
        str(pentad)
    )

    assert any(
        item.startswith("PASS [cross-module-state]:")
        for item in results
    ), results


def test_cross_module_state_warns_on_undeclared(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # app.js declares three slots — but the wizard uses a fourth,
    # undeclared one (window.phantomHex) that is neither in the
    # canonical declaration set nor in the known-safe whitelist.
    app_js = (
        '"use strict";\n'
        "window.currentData = null;\n"
        "window.originalHex = null;\n"
        "window.modifiedHex = null;\n"
        "\n"
        "function loadConnectors() { return null; }\n"
    )
    wizard_js = (
        "(function () {\n"
        "    var cd = window.currentData;\n"
        "    window.phantomHex = 'ff';\n"
        "    if (window.phantomHex) { return; }\n"
        "})();\n"
    )
    _synth_static_tree(project_root, app_js, wizard_js)

    results = governance_check.check_cross_module_state_contracts(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [cross-module-state]:")
    ]
    assert warns, results
    assert any("phantomHex" in item for item in warns), warns
    # Ensure the legitimate cross-module helpers and declared slots
    # never trip the check.
    assert not any("currentData" in item for item in warns), warns
    assert not any("originalHex" in item for item in warns), warns
    assert not any("modifiedHex" in item for item in warns), warns


def test_cross_module_state_catches_let_scoped_slot_regression(
    tmp_path,
):
    """Regression: reproduce the pre-c259894 state where app.js
    declared canonical slots as `let` (file-scoped) instead of
    assigning them onto window. Wizards still referenced
    window.currentData / window.originalHex and the check used to
    miss this because the slot names were hardcoded into the
    known-safe whitelist. Removing them from known_safe means the
    check now correctly flags the undeclared window references."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # let-scoped at module head — NOT on window. This was the
    # exact shape that allowed c259894 to ship.
    app_js = (
        '"use strict";\n'
        "let currentData = null;\n"
        "let originalHex = null;\n"
        "let modifiedHex = null;\n"
        "\n"
        "function loadConnectors() { return null; }\n"
    )
    wizard_js = (
        "(function () {\n"
        "    var cd = window.currentData;\n"
        "    if (window.originalHex) { return; }\n"
        "})();\n"
    )
    _synth_static_tree(project_root, app_js, wizard_js)

    results = governance_check.check_cross_module_state_contracts(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [cross-module-state]:")
    ]
    assert warns, results
    assert any(
        ("currentData" in item) or ("originalHex" in item)
        for item in warns
    ), warns


def test_cross_module_state_peer_of_app_js_scanned(tmp_path):
    """The cross-module-state sweep must cover peer-of-app.js
    modules (top-level static/*.js, app.js excluded) as well as
    wizards/*.js. Synth a peer module (NOT under wizards/) that
    references an undeclared window slot and assert the widened
    glob catches it as WARN."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    app_js = (
        '"use strict";\n'
        "window.currentData = null;\n"
        "window.originalHex = null;\n"
        "window.modifiedHex = null;\n"
        "\n"
        "function loadConnectors() { return null; }\n"
    )
    # Peer module sitting alongside app.js (NOT under wizards/).
    # It references an undeclared slot — the widened glob must
    # find it.
    peer_js = (
        "(function () {\n"
        "    if (window.undeclaredSlot) { return; }\n"
        "    window.undeclaredSlot = 1;\n"
        "})();\n"
    )
    static_dir = (
        project_root / "edid_wizard" / "web" / "static"
    )
    _write(static_dir / "app.js", app_js)
    _write(static_dir / "peer_module.js", peer_js)
    # Ensure wizards/ exists but is empty — exercises the peer-only
    # code path.
    (static_dir / "wizards").mkdir(parents=True, exist_ok=True)

    results = governance_check.check_cross_module_state_contracts(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [cross-module-state]:")
    ]
    assert warns, results
    assert any("undeclaredSlot" in item for item in warns), warns
    # The flagged file must be the peer module, not a wizard.
    assert any("peer_module.js" in item for item in warns), warns


# --- R-S23-AUDIT-GAP-2: cross-projection field coverage -------------------

def _synth_modifier_format_tree(
    project_root, modifier_body, format_body,
    modifier_name="hdmi.py",
):
    """Lay out the minimum edid_wizard/modifier/<file> +
    edid_wizard/format.py tree so the cross-projection-coverage
    check can parse a synth setter + formatter pair."""
    mod_dir = project_root / "edid_wizard" / "modifier"
    _write(mod_dir / modifier_name, modifier_body)
    # The check probes hdmi.py, cta.py, base.py, displayid.py — write
    # empty stubs for the ones the test does not exercise so the
    # "modules not found" early-exit does not fire.
    for other in ("hdmi.py", "cta.py", "base.py", "displayid.py"):
        if other == modifier_name:
            continue
        if not (mod_dir / other).exists():
            _write(mod_dir / other, "# empty\n")
    _write(
        project_root / "edid_wizard" / "format.py", format_body
    )


def test_cross_projection_coverage_pass_when_setter_has_formatter_match(
    tmp_path, monkeypatch,
):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # Synth setter that writes "foo_bar" + formatter that emits a
    # "Foo Bar" dict key. We monkeypatch CANONICAL_FIELD_LABEL_MAP
    # to include the mapping for the synthetic field so the heuristic
    # has somewhere to look.
    modifier_body = (
        "def set_foo_bar(edid, value):\n"
        "    return edid\n"
    )
    format_body = (
        "def format_hf_vsdb(edid):\n"
        "    return {\"Foo Bar\": str(edid.foo_bar)}\n"
    )
    _synth_modifier_format_tree(
        project_root, modifier_body, format_body
    )

    monkeypatch.setitem(
        governance_check.CANONICAL_FIELD_LABEL_MAP,
        "foo_bar",
        ("hf_vsdb", "Foo Bar"),
    )

    results = (
        governance_check.check_cross_projection_field_coverage(
            str(pentad)
        )
    )

    assert any(
        item.startswith("PASS [cross-projection-coverage]:")
        for item in results
    ), results
    assert not any(
        "foo_bar" in item and item.startswith("WARN")
        for item in results
    ), results


def test_cross_projection_coverage_warns_on_orphaned_setter(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # set_orphan_field is not in CANONICAL_FIELD_LABEL_MAP at all,
    # so the check should WARN about the missing mapping.
    modifier_body = (
        "def set_orphan_field(edid, v):\n"
        "    return edid\n"
    )
    format_body = (
        "def format_hf_vsdb(edid):\n"
        "    return {}\n"
    )
    _synth_modifier_format_tree(
        project_root, modifier_body, format_body
    )

    results = (
        governance_check.check_cross_projection_field_coverage(
            str(pentad)
        )
    )

    warns = [
        item for item in results
        if item.startswith("WARN [cross-projection-coverage]:")
    ]
    assert warns, results
    assert any("orphan_field" in item for item in warns), warns


# --- R-S23-AUDIT-GAP-3: async-load + listener race ------------------------

def test_async_load_race_pass_when_explicit_handling(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # _vicTable is assigned via await fetch; populate() guards on the
    # null state but ALSO writes user-visible feedback (innerHTML)
    # before the return — so the heuristic should not warn.
    app_js = (
        '"use strict";\n'
        "let _vicTable = null;\n"
        "async function loadVicTable() {\n"
        "    const resp = await fetch('/api/vic-table');\n"
        "    _vicTable = await resp.json();\n"
        "}\n"
        "function populate(filter) {\n"
        "    const sel = document.getElementById('x');\n"
        "    if (!_vicTable) {\n"
        "        sel.innerHTML = '<option>Loading...</option>';\n"
        "        return;\n"
        "    }\n"
        "    sel.innerHTML = _vicTable.map(e => e.label).join('');\n"
        "}\n"
        "document.getElementById('s').addEventListener('input', () => {\n"
        "    populate(document.getElementById('s').value);\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    assert any(
        item.startswith("PASS [async-load-race]:")
        for item in results
    ), results
    assert not any(
        item.startswith("WARN [async-load-race]:")
        for item in results
    ), results


def test_async_load_race_warns_on_silent_return(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # _vicTable is assigned via await fetch; populate() silently
    # returns when not loaded — no innerHTML/textContent feedback.
    # The check should WARN on the input listener that calls
    # populate().
    app_js = (
        '"use strict";\n'
        "let _vicTable = null;\n"
        "async function loadVicTable() {\n"
        "    const resp = await fetch('/api/vic-table');\n"
        "    _vicTable = await resp.json();\n"
        "}\n"
        "function populate(filter) {\n"
        "    if (!_vicTable) return;\n"
        "    const sel = document.getElementById('x');\n"
        "    sel.innerHTML = _vicTable.map(e => e.label).join('');\n"
        "}\n"
        "document.getElementById('s').addEventListener('input', () => {\n"
        "    populate(document.getElementById('s').value);\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [async-load-race]:")
    ]
    assert warns, results
    assert any(
        "_vicTable" in item for item in warns
    ), warns
    # Verify the warning carries the listener file+line location.
    assert any(
        "app.js:" in item for item in warns
    ), warns


def test_async_load_race_no_warn_on_unrelated_early_return(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # validate() has an early return guarded by `email`, but `email`
    # is a function-local form value, NOT assigned via await fetch —
    # so it must not appear in the async-state-names set, and no
    # warning should fire.
    app_js = (
        '"use strict";\n'
        "function validate() {\n"
        "    const email = document.getElementById('email').value;\n"
        "    if (!email) return;\n"
        "    submit();\n"
        "}\n"
        "document.getElementById('btn').addEventListener('click', () => {\n"
        "    validate();\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    assert not any(
        item.startswith("WARN [async-load-race]:")
        for item in results
    ), results
    assert any(
        item.startswith("PASS [async-load-race]:")
        for item in results
    ), results


# R-S24 regression: compound-guard handling. The S23 VIC picker bug
# shipped because `populateVicSelect` had `if (!sel || !_vicTable)
# return;` where `sel` is a DOM ref (NOT async-loaded) and
# `_vicTable` IS async-loaded. The original single-operand regex saw
# only `sel`, decided it was not in the async-state set, and emitted
# no warning. These tests pin the corrected compound-condition
# scan.

def test_async_load_race_compound_guard_or(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # Reproduce the actual S23 shape: compound `||` guard with a DOM
    # ref first and the async-loaded state second.
    app_js = (
        '"use strict";\n'
        "let _vicTable = null;\n"
        "async function loadVicTable() {\n"
        "    const resp = await fetch('/api/vic-table');\n"
        "    _vicTable = await resp.json();\n"
        "}\n"
        "function populateVicSelect(filter) {\n"
        "    const sel = document.getElementById('mod-video-vic');\n"
        "    if (!sel || !_vicTable) return;\n"
        "    sel.innerHTML = _vicTable.map(e => e.label).join('');\n"
        "}\n"
        "document.getElementById('s').addEventListener("
        "'input', () => {\n"
        "    populateVicSelect(document.getElementById('s').value);\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [async-load-race]:")
    ]
    assert warns, results
    # The warning attributes to the async-loaded state name, not the
    # leading DOM ref.
    assert any("_vicTable" in item for item in warns), warns
    # Listener location is still surfaced.
    assert any("app.js:" in item for item in warns), warns


def test_async_load_race_compound_guard_and(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # `&&` form: same async-load risk, different join operator.
    app_js = (
        '"use strict";\n'
        "let _vicTable = null;\n"
        "async function loadVicTable() {\n"
        "    const resp = await fetch('/api/vic-table');\n"
        "    _vicTable = await resp.json();\n"
        "}\n"
        "function populate(filter) {\n"
        "    const sel = document.getElementById('x');\n"
        "    if (!sel && !_vicTable) return;\n"
        "    sel.innerHTML = _vicTable.map(e => e.label).join('');\n"
        "}\n"
        "document.getElementById('s').addEventListener("
        "'input', () => {\n"
        "    populate(document.getElementById('s').value);\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [async-load-race]:")
    ]
    assert warns, results
    assert any("_vicTable" in item for item in warns), warns


def test_async_load_race_strict_equals_null(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # Strict-equality null guard — the literal pattern called out in
    # the check docstring as the original S23 reproducer.
    app_js = (
        '"use strict";\n'
        "let _vicTable = null;\n"
        "async function loadVicTable() {\n"
        "    const resp = await fetch('/api/vic-table');\n"
        "    _vicTable = await resp.json();\n"
        "}\n"
        "function populate(filter) {\n"
        "    if (_vicTable === null) return;\n"
        "    const sel = document.getElementById('x');\n"
        "    sel.innerHTML = _vicTable.map(e => e.label).join('');\n"
        "}\n"
        "document.getElementById('s').addEventListener("
        "'input', () => {\n"
        "    populate(document.getElementById('s').value);\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    warns = [
        item for item in results
        if item.startswith("WARN [async-load-race]:")
    ]
    assert warns, results
    assert any("_vicTable" in item for item in warns), warns


def test_async_load_race_no_warn_when_explicit_compound(tmp_path):
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)

    # Compound guard with explicit user-visible Loading state in the
    # if-body — must NOT warn (the heuristic's escape hatch).
    app_js = (
        '"use strict";\n'
        "let _vicTable = null;\n"
        "async function loadVicTable() {\n"
        "    const resp = await fetch('/api/vic-table');\n"
        "    _vicTable = await resp.json();\n"
        "}\n"
        "function populate(filter) {\n"
        "    const sel = document.getElementById('x');\n"
        "    if (!sel || !_vicTable) {\n"
        "        sel.innerHTML = '<option>Loading...</option>';\n"
        "        return;\n"
        "    }\n"
        "    sel.innerHTML = _vicTable.map(e => e.label).join('');\n"
        "}\n"
        "document.getElementById('s').addEventListener("
        "'input', () => {\n"
        "    populate(document.getElementById('s').value);\n"
        "});\n"
    )
    _synth_static_tree(project_root, app_js, "// no wizards\n")

    results = governance_check.check_async_load_listener_race(
        str(pentad)
    )

    assert not any(
        item.startswith("WARN [async-load-race]:")
        for item in results
    ), results
    assert any(
        item.startswith("PASS [async-load-race]:")
        for item in results
    ), results


# --- R-S25-AUDIT-GAP-1: distro-tool routing through backend cascade -------
#
# Regression fixtures pin the LITERAL pre-fix shapes per memory
# feedback_regression_check_needs_historical_bug_test.

def _synth_persist_tree(project_root, persist_body):
    """Drop a minimal edid_wizard/persist.py at project_root."""
    (project_root / "edid_wizard").mkdir(parents=True)
    (project_root / "edid_wizard" / "persist.py").write_text(
        persist_body, encoding="utf-8"
    )


def test_bootloader_initramfs_routing_passes_post_fix_shape(tmp_path):
    """Post-S25-fix shape: bootloader-mediated call with legacy
    fallback else branch. Must PASS."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "def _run_grubby_args(args, timeout):\n"
        "    return subprocess.run(['grubby', *args], timeout=timeout)\n"
        "def install_firmware_edid(connector, data, *,\n"
        "                          bootloader=None, initramfs=None):\n"
        "    cmdline = 'drm.edid_firmware=foo'\n"
        "    if bootloader is not None:\n"
        "        bootloader.add_kernel_arg(cmdline)\n"
        "    else:\n"
        "        _run_grubby_args(\n"
        "            ['--update-kernel=ALL', f'--args={cmdline}'],\n"
        "            timeout=30,\n"
        "        )\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    assert any(
        item.startswith("PASS [bootloader-initramfs-routing]:")
        for item in results
    ), results
    assert not any(
        item.startswith("FAIL [bootloader-initramfs-routing]:")
        for item in results
    ), results


def test_bootloader_initramfs_routing_fails_on_pre_s25_grubby_shape(
    tmp_path,
):
    """REGRESSION FIXTURE — pre-S25-fix install_firmware_edid called
    _run_grubby_args directly with no `bootloader is None` guard. The
    cross-distro harness caught this; the check MUST flag it."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "_GRUBBY_TIMEOUT = 30\n"
        "def _run_grubby_args(args, *, timeout):\n"
        "    return subprocess.run(['grubby', *args], timeout=timeout)\n"
        "def install_firmware_edid(connector, data, *,\n"
        "                          bootloader=None, initramfs=None):\n"
        "    cmdline = 'drm.edid_firmware=foo'\n"
        "    # Pre-S25-fix — silent on Arch/Debian/Ubuntu.\n"
        "    grubby_applied = _run_grubby_args(\n"
        "        ['--update-kernel=ALL', f'--args={cmdline}'],\n"
        "        timeout=_GRUBBY_TIMEOUT,\n"
        "    )\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    fails = [
        item for item in results
        if item.startswith("FAIL [bootloader-initramfs-routing]:")
    ]
    assert fails, f"check should have flagged pre-S25 shape: {results}"
    assert any("install_firmware_edid" in f for f in fails), fails
    assert any("_run_grubby_args" in f for f in fails), fails


def test_bootloader_initramfs_routing_fails_on_pre_w9d_dracut_shape(
    tmp_path,
):
    """REGRESSION FIXTURE — pre-W9d-fix install_firmware_edid called
    _run_dracut_regenerate directly with no `initramfs is None` guard.
    The check MUST flag it."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "_DRACUT_TIMEOUT = 300\n"
        "def _run_dracut_regenerate(*, timeout):\n"
        "    return subprocess.run(\n"
        "        ['dracut', '--regenerate-all', '--force'],\n"
        "        timeout=timeout,\n"
        "    )\n"
        "def install_firmware_edid(connector, data, *,\n"
        "                          bootloader=None, initramfs=None):\n"
        "    _run_dracut_regenerate(timeout=_DRACUT_TIMEOUT)\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    fails = [
        item for item in results
        if item.startswith("FAIL [bootloader-initramfs-routing]:")
    ]
    assert fails, f"check should have flagged pre-W9d shape: {results}"
    assert any("install_firmware_edid" in f for f in fails), fails
    assert any("_run_dracut_regenerate" in f for f in fails), fails


def test_bootloader_initramfs_routing_flags_direct_subprocess_grubby(
    tmp_path,
):
    """A direct subprocess.run(['grubby', ...]) bypassing the wrapper
    must also flag — the antipattern fingerprint is the literal tool
    name at the head of the args list, not the wrapper name."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "def remove_firmware_edid(connector, *,\n"
        "                         bootloader=None, initramfs=None):\n"
        "    subprocess.run(\n"
        "        ['grubby', '--update-kernel=ALL',\n"
        "         '--remove-args=drm.edid_firmware=foo'],\n"
        "        check=True,\n"
        "    )\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    fails = [
        item for item in results
        if item.startswith("FAIL [bootloader-initramfs-routing]:")
    ]
    assert fails, results
    assert any("remove_firmware_edid" in f for f in fails), fails
    assert any("grubby" in f for f in fails), fails


def test_bootloader_initramfs_routing_skips_exempt_helpers(tmp_path):
    """_run_grubby_args IS the wrapper — EXEMPT_FUNCS must skip it."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "def _run_grubby_args(args, *, timeout):\n"
        "    return subprocess.run(\n"
        "        ['grubby', *args], timeout=timeout, check=True,\n"
        "    )\n"
        "def _run_dracut_regenerate(*, timeout):\n"
        "    return subprocess.run(\n"
        "        ['dracut', '--regenerate-all', '--force'],\n"
        "        timeout=timeout, check=True,\n"
        "    )\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    assert not any(
        item.startswith("FAIL [bootloader-initramfs-routing]:")
        for item in results
    ), results


def test_bootloader_initramfs_routing_handles_missing_persist_py(
    tmp_path,
):
    """Adopter project / partial checkout — INFO + skip, no crash."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    assert any(
        item.startswith("INFO [bootloader-initramfs-routing]:")
        for item in results
    ), results


def test_bootloader_initramfs_routing_passes_on_real_persist_py():
    """Run against the ACTUAL edid_wizard/persist.py post-S25 fix.
    Must PASS — confirms the check doesn't false-positive on
    production code."""
    # abspath() on __file__ guards against the trailing-slash
    # recurrence pattern (pattern-sweep "double dirname without
    # abspath"): a non-normalized __file__ inside nested dirname()
    # calls can leave a trailing slash that walks one level too
    # high. Wrap the innermost arg, not the outer result.
    pentad = os.path.join(
        os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))
        ),
        "pentad",
    )
    results = governance_check.check_bootloader_initramfs_routing(
        pentad
    )
    assert any(
        item.startswith("PASS [bootloader-initramfs-routing]:")
        for item in results
    ), results
    assert not any(
        item.startswith("FAIL [bootloader-initramfs-routing]:")
        for item in results
    ), results


def test_bootloader_initramfs_routing_flags_render_prefix_grubby(
    tmp_path,
):
    """REGRESSION FIXTURE — R-S25-1 follow-on. Pre-S26-extension, the
    check scoped only install_/remove_/_install_ prefixes and silently
    skipped render_* surfaces. A render_* function shelling to grubby
    is the same antipattern fingerprint; the extended check MUST
    flag it."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "def render_my_thing(connector):\n"
        "    subprocess.run(\n"
        "        ['grubby', '--info=ALL'],\n"
        "        check=True,\n"
        "    )\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    fails = [
        item for item in results
        if item.startswith("FAIL [bootloader-initramfs-routing]:")
    ]
    assert fails, f"check should have flagged render_* grubby: {results}"
    assert any("render_my_thing" in f for f in fails), fails
    assert any("grubby" in f for f in fails), fails


def test_bootloader_initramfs_routing_flags_get_persistence_dracut_glob(
    tmp_path,
):
    """REGRESSION FIXTURE — R-S25-2 pre-fix get_persistence_status
    globbed /etc/dracut.conf.d/ directly instead of asking the resolved
    InitramfsBackend. The extended check MUST flag direct distro-config
    -dir probes inside get_persistence_* surfaces."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "from pathlib import Path\n"
        "def get_persistence_status(connector):\n"
        "    dracut_conf_d = Path('/etc/dracut.conf.d')\n"
        "    if dracut_conf_d.exists():\n"
        "        for f in dracut_conf_d.glob('edid-wizard-*.conf'):\n"
        "            return True\n"
        "    return False\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    fails = [
        item for item in results
        if item.startswith("FAIL [bootloader-initramfs-routing]:")
    ]
    assert fails, (
        f"check should have flagged get_persistence_* dracut.conf.d "
        f"probe: {results}"
    )
    assert any("get_persistence_status" in f for f in fails), fails
    assert any("/etc/dracut.conf.d" in f for f in fails), fails


def test_bootloader_initramfs_routing_skips_out_of_scope_helper(
    tmp_path,
):
    """NEGATIVE FIXTURE — bounds the extended scope. A helper named
    neither install_/remove_/_install_/render_/get_persistence_ that
    shells to grubby must NOT be flagged. Proves the prefix list isn't
    inadvertently catch-all."""
    project_root = tmp_path / "edid-wizard"
    pentad = project_root / "pentad"
    pentad.mkdir(parents=True)
    _synth_persist_tree(project_root, (
        "import subprocess\n"
        "def some_other_helper(connector):\n"
        "    subprocess.run(\n"
        "        ['grubby', '--info=ALL'],\n"
        "        check=True,\n"
        "    )\n"
    ))
    results = governance_check.check_bootloader_initramfs_routing(
        str(pentad)
    )
    assert not any(
        item.startswith("FAIL [bootloader-initramfs-routing]:")
        for item in results
    ), results
    assert any(
        item.startswith("PASS [bootloader-initramfs-routing]:")
        for item in results
    ), results


# --- L-32 INC2-E14: scoped tests for the Increment 2 validator substrate ---
# Appended per INC2 §4 (T1-T11). Fixtures are synthetic tmp-dir pentads,
# never the live tree, except where stated (T11 resolves _TR_DOC_PATHS
# against the live pentad/). Exit-code tests invoke gc by subprocess from
# the project root. All test names carry the inc2 prefix (pytest -k inc2).


_INC2_PROJECT_ROOT = os.path.dirname(
    os.path.abspath(governance_check.__file__)
)

# The 12 base-battery tags named by INC2 §3 E3's registered-tag census.
_INC2_BASE_BATTERY_TAGS = {
    "L1", "tr-completeness", "L2", "CFC", "propagation",
    "carry-forward", "overhead", "findings-expiry", "cache-audit",
    "history-rotation", "orphan-items", "artifact-sharing",
}


def _inc2_run_gc(args):
    """Invoke governance_check.py by subprocess from the project root."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null")
    # Hermeticity (w1-f8): never let an ambient Veritas source flip
    # check_structure off the _TR_SECTION_ANCHORS fallback inside fixtures.
    env.pop("VERITAS_SOURCE_DIR", None)
    return subprocess.run(
        [sys.executable, "governance_check.py", *args],
        cwd=_INC2_PROJECT_ROOT, capture_output=True, text=True, env=env,
    )


def _inc2_green_pentad(tmp_path):
    """Synthetic structurally-green pentad (the T3 fixture shape):
    every table-required section present; the Constitution's Truth
    Ritual carries the 14 tr-completeness keywords; State.md carries
    NO parsable 'Last session' row, so the session-opening retro
    region — including the unmapped, HIGH-defaulting tr-depth /
    debrief-complete FAIL surfaces — is skipped; Handoff_reference.md
    is present WITHOUT '## Glossary', the one benign WARN-only
    condition with no FAIL co-trip."""
    pentad = tmp_path / "pentad"
    tr_body = (
        "Phase A — gather. Phase B — verify. Phase C — write.\n"
        "Phase D — finalize.\n"
        "SELF-INTEGRATE, PROPAGATION CHECKLIST, ANTI-COMPRESSION,\n"
        "SESSION INVENTORY, ASSUMPTION CHALLENGE, DECISION INVENTORY,\n"
        "PERSISTENCE CHECK, EXPORT, CLEANUP, memory.md\n"
    )
    for family in governance_check._TR_FAMILIES:
        sections = governance_check._TR_SECTION_ANCHORS[family]["sections"]
        parts = [f"# {family.upper()}\n"]
        for section in sections:
            if section == "## The Truth Ritual":
                parts.append(f"{section}\n\n{tr_body}\n")
            elif section == "## Carry-Forward":
                parts.append(
                    "## Carry-Forward\n\n"
                    "| Field | Value |\n"
                    "|---|---|\n"
                    "| Date | (unset) |\n\n"
                )
            else:
                parts.append(f"{section}\n\n(none)\n\n")
        _write(
            pentad / governance_check._TR_DOC_PATHS[family],
            "\n".join(parts),
        )
    _write(
        pentad / "handoff" / "Handoff_reference.md",
        "# HANDOFF REFERENCE\n\n## Notes\n\n(none)\n",
    )
    return str(pentad)


def _inc2_seed_baseline(path, sig, runs):
    """Write a baseline file in the E4 schema with one signature."""
    path.write_text(
        json.dumps({
            "schema": 1,
            "emitted": "S1 2026-06-01",
            "signatures": {sig: {"first_seen": "S1", "runs": runs}},
        }),
        encoding="utf-8",
    )


def _inc2_glossary_warn(pentad, project_root):
    """Run the battery once and return (warn_line, signature) for the
    fixture's single glossary WARN, verifying the fixture is
    structurally green (severity.high EMPTY) — executed-fixture
    verification."""
    parsed = json.loads(governance_check.check_session_opening(
        pentad, project_root=project_root))
    assert parsed["severity"]["high"] == [], parsed["severity"]["high"]
    glossary = [d for d in parsed["details"]
                if d.startswith("WARN [glossary]")]
    assert len(glossary) == 1, parsed["details"]
    return glossary[0], governance_check._warn_signature(glossary[0])


def _inc2_registered_tags(source, func_name):
    """AST census: every string literal that is the first element of a
    tuple registered into the checks / init_checks lists (list-literal,
    .append and .insert forms) of the named function."""
    tree = ast.parse(source)
    fn = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == func_name
    )
    tags = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            if (
                len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ("checks", "init_checks")
                and isinstance(node.value, ast.List)
            ):
                for elt in node.value.elts:
                    if (
                        isinstance(elt, ast.Tuple) and elt.elts
                        and isinstance(elt.elts[0], ast.Constant)
                        and isinstance(elt.elts[0].value, str)
                    ):
                        tags.append(elt.elts[0].value)
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in ("append", "insert")
                and isinstance(func.value, ast.Name)
                and func.value.id in ("checks", "init_checks")
                and node.args
            ):
                arg = node.args[-1]
                if (
                    isinstance(arg, ast.Tuple) and arg.elts
                    and isinstance(arg.elts[0], ast.Constant)
                    and isinstance(arg.elts[0].value, str)
                ):
                    tags.append(arg.elts[0].value)
    return tags


def test_inc2_t1_severity_map_census():
    """T1: every battery-registered tag has an EXPLICIT _CHECK_SEVERITY
    entry (AST walk, not line-grep — split-string emissions make
    single-line greps a lower bound); unmapped tags default HIGH;
    'tr-entry-caps' is the forward-declared LOW entry."""
    with open(inspect.getsourcefile(governance_check.check_session_opening), encoding="utf-8") as f:
        source = f.read()
    opening = _inc2_registered_tags(source, "check_session_opening")
    debrief = _inc2_registered_tags(source, "check_debrief_mechanical")
    # Census sanity: the walker sees the list-literal form (base
    # battery), the .append form (E10's registration) and the .insert
    # form (self-consistency) in check_session_opening, and the
    # init_checks list in check_debrief_mechanical.
    assert set(opening) >= _INC2_BASE_BATTERY_TAGS, set(opening)
    assert "identity-stamp" in opening
    assert "self-consistency" in opening
    assert "L1" in debrief and "count-sync" in debrief
    unmapped = sorted(
        tag for tag in set(opening) | set(debrief)
        if tag not in governance_check._CHECK_SEVERITY
    )
    assert unmapped == [], unmapped
    assert governance_check._severity_for("no-such-tag") == "HIGH"
    assert governance_check._CHECK_SEVERITY["tr-entry-caps"] == "LOW"


def test_inc2_t2_high_fail_exits_1(tmp_path):
    """T2: a pentad missing a primary doc emits FAIL [L1],
    severity.high is non-empty and the subprocess exits 1 —
    behavior-preservation witness: today's halt class still halts."""
    pentad = _inc2_green_pentad(tmp_path)
    os.remove(os.path.join(pentad, "roadmap", "Roadmap.md"))
    proc = _inc2_run_gc(
        ["check", pentad, "--project-root", str(tmp_path)]
    )
    parsed = json.loads(proc.stdout)
    assert "FAIL [L1]: missing roadmap/Roadmap.md" in parsed["details"]
    assert parsed["severity"]["high"], parsed["severity"]
    assert proc.returncode == 1


def test_inc2_t3_med_only_aged_warn_exits_0(tmp_path):
    """T3: a structurally green fixture whose one benign WARN is
    baseline-seeded at the aging threshold yields the AGED FAIL at MED,
    severity.high EMPTY, and subprocess exit 0 (HIGH-only exit-1)."""
    pentad = _inc2_green_pentad(tmp_path)
    _, sig = _inc2_glossary_warn(pentad, str(tmp_path))
    base = tmp_path / "baseline.json"
    _inc2_seed_baseline(
        base, sig, governance_check._WARN_AGING_THRESHOLD
    )
    proc = _inc2_run_gc(
        ["check", pentad, "--project-root", str(tmp_path),
         "--baseline", str(base)]
    )
    parsed = json.loads(proc.stdout)
    aged = [d for d in parsed["details"]
            if d.startswith("FAIL [glossary]: AGED WARN")]
    assert aged, parsed["details"]
    assert parsed["severity"]["high"] == [], parsed["severity"]["high"]
    assert parsed["severity"]["med"], parsed["severity"]
    assert proc.returncode == 0


def test_inc2_t3_orphan_items_cotrips_l1(tmp_path):
    """T3 co-trip negative control (the literal historical shape):
    a missing Roadmap.md trips BOTH the orphan-items missing-doc FAIL
    and a HIGH L1 FAIL in one run — pinning that orphan-items'
    missing-doc FAIL forms are UNUSABLE for MED-only-exit fixtures."""
    pentad = _inc2_green_pentad(tmp_path)
    os.remove(os.path.join(pentad, "roadmap", "Roadmap.md"))
    parsed = json.loads(governance_check.check_session_opening(
        pentad, project_root=str(tmp_path)))
    details = parsed["details"]
    assert "FAIL [orphan-items]: Roadmap.md not found" in details
    assert any(d.startswith("FAIL [L1]: missing") for d in details)


def test_inc2_t4_signature_normalization():
    """T4: literal historical WARN shapes normalize to EQUAL signatures
    across session-number drift; signatures stay tag-scoped."""
    ws = governance_check._warn_signature
    hist_a = ("WARN [session-opening]: 2 History gap(s): Session(s) "
              "24, 25 — missing from History and History_archive")
    hist_b = ("WARN [session-opening]: 2 History gap(s): Session(s) "
              "25, 26 — missing from History and History_archive")
    assert ws(hist_a) == ws(hist_b)
    pad_a = ("WARN [session-opening]: previous session scratchpad "
             "(s27) still exists — TR CLEANUP may not have run")
    pad_b = ("WARN [session-opening]: previous session scratchpad "
             "(s28) still exists — TR CLEANUP may not have run")
    assert ws(pad_a) == ws(pad_b)
    # ISO dates and hex runs also collapse (the E4 normalizer set).
    assert (ws("WARN [x]: emitted 2026-06-01 at deadbeef01")
            == ws("WARN [x]: emitted 2026-06-11 at 0123abcd9"))
    # Tag-scoped: identical bodies under different tags differ.
    assert (ws("WARN [glossary]: same body text")
            != ws("WARN [overhead]: same body text"))


def test_inc2_t5_inheritance_counter_semantics(tmp_path):
    """T5: below threshold the WARN is unchanged and INHERITED; at
    threshold it is REPLACED by the AGED MED FAIL; a NEW WARN (absent
    from the baseline) is never aged."""
    pentad = _inc2_green_pentad(tmp_path)
    warn, sig = _inc2_glossary_warn(pentad, str(tmp_path))
    base = tmp_path / "baseline.json"
    threshold = governance_check._WARN_AGING_THRESHOLD

    # Below threshold: unchanged, classified INHERITED, no aging.
    _inc2_seed_baseline(base, sig, threshold - 1)
    parsed = json.loads(governance_check.check_session_opening(
        pentad, project_root=str(tmp_path), baseline_path=str(base)))
    assert warn in parsed["details"]
    assert warn in parsed["warns"]["inherited"]
    assert not any(d.startswith("FAIL [glossary]")
                   for d in parsed["details"])

    # At threshold: REPLACED by the AGED FAIL, partitioned MED.
    _inc2_seed_baseline(base, sig, threshold)
    parsed = json.loads(governance_check.check_session_opening(
        pentad, project_root=str(tmp_path), baseline_path=str(base)))
    aged = (f"FAIL [glossary]: AGED WARN "
            f"(inherited x{threshold}): {warn}")
    assert aged in parsed["details"], parsed["details"]
    assert warn not in parsed["details"]
    assert aged in parsed["severity"]["med"]
    assert aged not in parsed["severity"]["high"]

    # NEW (signature absent from baseline): never aged, classified NEW.
    _inc2_seed_baseline(base, "[unrelated] other signature <N>", 99)
    parsed = json.loads(governance_check.check_session_opening(
        pentad, project_root=str(tmp_path), baseline_path=str(base)))
    assert warn in parsed["warns"]["new"]
    assert warn in parsed["details"]
    assert not any(d.startswith("FAIL [glossary]")
                   for d in parsed["details"])


def test_inc2_t6_cap_class_never_ages():
    """T6: a synthesized WARN [tr-entry-caps] seeded at runs=99 stays a
    WARN — zero FAIL [tr-entry-caps] lines anywhere (the
    no-cap-FAIL-form-on-any-axis pin; the exemption is dormant but
    live by construction)."""
    warn = ("WARN [tr-entry-caps]: S30 handoff.recent_session entry "
            "14 lines over cap 10 — ACCEPTED over-cap entry")
    sig = governance_check._warn_signature(warn)
    out = governance_check._postprocess_warns(
        [warn], {sig: {"first_seen": "S1", "runs": 99}})
    assert warn in out
    assert not any("FAIL [tr-entry-caps]" in line for line in out), out
    # Negative control: the identical shape under a NON-exempt tag DOES
    # escalate at the same runs value — the class exemption, not a dead
    # counter, is what protects the cap class.
    other = warn.replace("[tr-entry-caps]", "[glossary]", 1)
    other_sig = governance_check._warn_signature(other)
    out = governance_check._postprocess_warns(
        [other], {other_sig: {"first_seen": "S1", "runs": 99}})
    assert any(
        line.startswith("FAIL [glossary]: AGED WARN (inherited x99)")
        for line in out
    ), out


def test_inc2_t7_suppression_before_counter(tmp_path, monkeypatch):
    """T7: a suppressed signature is absent from warns.new /
    warns.inherited / details, never ages even at runs=99 (suppression
    applies BEFORE the counter), and the INFO [warn-baseline] summary
    counts it."""
    pentad = _inc2_green_pentad(tmp_path)
    warn, sig = _inc2_glossary_warn(pentad, str(tmp_path))
    base = tmp_path / "baseline.json"
    _inc2_seed_baseline(base, sig, 99)  # would age were the counter first
    monkeypatch.setitem(
        governance_check._WARN_SUPPRESSIONS, sig, "test: T7 fixture"
    )
    parsed = json.loads(governance_check.check_session_opening(
        pentad, project_root=str(tmp_path), baseline_path=str(base)))
    assert warn not in parsed["details"]
    assert not any("[glossary]" in d for d in parsed["details"])
    assert warn not in parsed["warns"]["new"]
    assert warn not in parsed["warns"]["inherited"]
    assert "INFO [warn-baseline]: 1 suppressed" in parsed["details"]


def _inc2_memory_fixture(tmp_path):
    """State fixture for the memory producer/gate tests: Last session
    Session 41, a marked Carry-Forward body, and a following section
    that must NOT leak into the briefing."""
    project_root = tmp_path / "proj"
    pentad = project_root / "pentad"
    _write(
        pentad / "state" / "State.md",
        """# STATE

## Carry-Forward

| Field | Value |
|---|---|
| Last session | Session 41 |
CF-BODY-MARKER alpha bravo

## Active Work

NOT-IN-BRIEFING marker
""",
    )
    return project_root, pentad


def test_inc2_t8_producer_gate_roundtrip(tmp_path):
    """T8: producer/gate round-trip + never-absorbs-stale (S-P2's
    tool-tier regression). Producer and gate agree by construction on
    the ONE session field; the gate never mutates, never deletes."""
    project_root, pentad = _inc2_memory_fixture(tmp_path)

    briefing = governance_check._assemble_memory_md(str(pentad))
    assert briefing.splitlines()[0] == "# S42 Boot Briefing"
    assert ("run the gate FIRST before reading/deleting this briefing"
            in briefing)
    assert "| Last session | Session 41 |" in briefing
    assert "CF-BODY-MARKER alpha bravo" in briefing
    assert "NOT-IN-BRIEFING" not in briefing

    # Gate on the produced file -> PASS (agreement by construction).
    mem = project_root / "memory.md"
    mem.write_text(briefing, encoding="utf-8")
    assert governance_check.check_memory_briefing(
        str(pentad), str(project_root)) == ["PASS [memory-briefing]"]

    # Stale header -> STALE FAIL form; bytes identical afterwards.
    mem.write_text("# S41 Boot Briefing\n\nleftover nuance\n",
                   encoding="utf-8")
    before = mem.read_bytes()
    out = governance_check.check_memory_briefing(
        str(pentad), str(project_root))
    assert len(out) == 1, out
    assert out[0].startswith("FAIL [memory-briefing]")
    assert "STALE briefing — header S41, expected S42" in out[0]
    assert mem.read_bytes() == before  # never mutates, never deletes

    # Reconstruct: banner + CF body + static rules; stale untouched.
    rebuilt = governance_check._reconstruct_boot_briefing(str(pentad))
    assert rebuilt.splitlines()[0] == "# S42 Boot Briefing"
    assert ("> RECONSTRUCTED from committed State.md — the TR-authored "
            "in-flight nuance is the one unrecoverable loss") in rebuilt
    assert "CF-BODY-MARKER alpha bravo" in rebuilt
    assert ("run the gate FIRST before reading/deleting this briefing"
            in rebuilt)
    assert mem.read_bytes() == before

    # Absent file -> ABSENT FAIL form.
    mem.unlink()
    out = governance_check.check_memory_briefing(
        str(pentad), str(project_root))
    assert len(out) == 1, out
    assert "memory.md absent — prior TR skipped Phase-D MEMORY" in out[0]

    # Head-window boundary: a header buried past the 400-byte head is
    # NOT a PASS (the gate reads only the first 400 bytes).
    mem.write_text("x" * 401 + "\n# S42 Boot Briefing\n",
                   encoding="utf-8")
    out = governance_check.check_memory_briefing(
        str(pentad), str(project_root))
    assert out != ["PASS [memory-briefing]"]
    assert out and out[0].startswith("FAIL [memory-briefing]")

    # A counterless pentad fails loudly (no silent default).
    _write(pentad / "state" / "State.md",
           "# STATE\n\n## Carry-Forward\n\nno counter row here\n")
    with pytest.raises(Exception, match=r"(?i)last[ _-]?session|session counter|carry-forward"):
        governance_check._read_last_session(str(pentad))


def test_inc2_t9_close_end_runs_shared_predicate(tmp_path):
    """T9: check_tr_execution runs the SAME shared predicate at the
    close end — a stale briefing surfaces the [memory-briefing] STALE
    FAIL in the session that caused it."""
    project_root, pentad = _inc2_memory_fixture(tmp_path)
    (project_root / "memory.md").write_text(
        "# S41 Boot Briefing\n\nleftover\n", encoding="utf-8")
    results = governance_check.check_tr_execution(
        str(pentad), str(project_root))
    stale = [r for r in results
             if r.startswith("FAIL [memory-briefing]")]
    assert len(stale) == 1, results
    assert "STALE briefing — header S41, expected S42" in stale[0]


def test_inc2_t10_identity_stamp_literal_banned_forms(tmp_path):
    """T10: the literal banned forms WARN with doc+line; the strip
    helper removes both and reports 2 hits; a clean fixture yields the
    PASS line and zero WARNs."""
    pentad = tmp_path / "pentad"
    doc = """# STATE

## Carry-Forward

Co-Authored-By: Claude <noreply@anthropic.com>
Contributor: <model>
ordinary narrative line
"""
    _write(pentad / "state" / "State.md", doc)
    results = governance_check.check_identity_stamps(str(pentad))
    warns = [r for r in results
             if r.startswith("WARN [identity-stamp]")]
    assert len(warns) == 2, results
    assert any("state/State.md:5 carries" in w for w in warns), warns
    assert any("state/State.md:6 carries" in w for w in warns), warns
    assert not any(r.startswith("PASS") for r in results)

    stripped, hits = governance_check._strip_identity_stamps(doc)
    assert len(hits) == 2, hits
    assert "Co-Authored-By" not in stripped
    assert "Contributor:" not in stripped
    assert "ordinary narrative line" in stripped

    clean = tmp_path / "clean" / "pentad"
    _write(clean / "state" / "State.md",
           "# STATE\n\nplain narrative, no stamps\n")
    results = governance_check.check_identity_stamps(str(clean))
    assert len(results) == 1, results
    assert results[0].startswith("PASS [identity-stamp]")


def test_inc2_t10_identity_stamp_carveout_negative(tmp_path):
    """T10 carve-out negative fixture: the two sanctioned structural
    session-metadata forms produce ZERO WARNs, round-trip the strip
    byte-identically with 0 hits, and match NONE of the
    _IDENTITY_STAMP_RES patterns directly — the zero-WARN result holds
    from the patterns alone."""
    sml_row = "Session 41: Claude Opus 4.6 (1M context)"
    model_row = "**Model:** Claude Opus 4.7"
    for entry in governance_check._IDENTITY_STAMP_RES:
        pattern = entry[0]
        assert pattern.search(sml_row) is None, pattern.pattern
        assert pattern.search(model_row) is None, pattern.pattern

    pentad = tmp_path / "pentad"
    doc = f"""# HANDOFF

## Session Model Log

{sml_row}

## Recent Sessions

{model_row}
"""
    _write(pentad / "handoff" / "Handoff.md", doc)
    results = governance_check.check_identity_stamps(str(pentad))
    assert not any(r.startswith("WARN [identity-stamp]")
                   for r in results), results
    assert any(r.startswith("PASS [identity-stamp]") for r in results)

    stripped, hits = governance_check._strip_identity_stamps(doc)
    assert hits == []
    assert stripped == doc  # byte-identical


def test_inc2_t11_shape_tables():
    """T11: table keying, live-doc resolution, archive-destination
    well-formedness, the three parse fields, the op vocabulary and the
    fence->doc binding closure."""
    g = governance_check
    families = set(g._TR_FAMILIES)
    assert set(g._TR_DOC_PATHS) == families
    assert set(g._TR_REFERENCE_PATHS) == families - {"history"}
    assert set(g._TR_ARCHIVE_PATHS) == families

    live_pentad = os.path.join(_INC2_PROJECT_ROOT, "pentad")
    for rel in g._TR_DOC_PATHS.values():
        assert os.path.isfile(os.path.join(live_pentad, rel)), rel
    assert os.path.isfile(
        os.path.join(live_pentad, g._TR_ARCHIVE_PATHS["history"])
    )
    for family, rel in g._TR_ARCHIVE_PATHS.items():
        # WELL-FORMED relpath under the family dir (existence NOT
        # asserted for the four Increment 4 destinations).
        assert not os.path.isabs(rel), rel
        assert ".." not in rel.split("/"), rel
        assert rel.split("/")[0] == family, rel
        assert rel.endswith(".md"), rel

    assert set(g._TR_FIELD_PARSE) == {
        "last_session", "profile", "gov_version",
    }

    ops = {"REPLACE", "PREPEND", "APPEND", "REWRITE", "DECISION"}
    non_spliced = {"deliverables", "memory.in_flight"}
    for fence, (op, required) in g._TR_FIELD_OPS.items():
        assert op in ops, fence
        assert isinstance(required, bool), fence
        if fence in non_spliced:
            continue
        binding = g._TR_FENCE_DOC[fence]
        assert binding is not None, fence
        assert binding[0] in g._TR_DOC_PATHS, fence


# --- L-32 INC3-E8: boot-composer test battery (T1-T7) ---
# Appended per INC3 §5. Fixtures are throwaway tmp_path projects with
# their OWN minimal pentad skeleton, OWN State 'Last session' rows and
# OWN .methodology/work-ledger.md — never the live tree's dated values
# (R23). Exit-code fixtures' co-trip surface was verified BY EXECUTION
# before pinning asserts (INC3 §5 fixture caveat, S-cf4 lesson): the
# skeleton below, WITH its parsable 'Last session | Session 27' row
# activating the retro region, yields an EMPTY severity.high bucket
# (WARN-tier findings only). Preservation/branch asserts stay
# exit-agnostic. All names carry the inc3 prefix (pytest -k inc3).


_INC3_PROJECT_ROOT = os.path.dirname(
    os.path.abspath(governance_check.__file__)
)

# Fixture-B ledger (INC3 §5 T6): NO open P1 block — an OPEN+priority-2
# decoy and a CLOSED+priority-1 decoy (together they defeat an unsound
# whole-file two-grep conjunction: both greps hit, yet no single block
# carries both), plus an id-bearing OPEN+priority-1 block INSIDE the
# in_flight: top-level key (never an enumeration source).
_INC3_LEDGER_DECOYS = """# Work ledger

THE BACKLOG OF RECORD (fixture).

backlog:
  - id: L-78
    status: OPEN
    priority: 2
  - id: L-79
    status: CLOSED
    priority: 1
in_flight:
  - id: L-99
    status: OPEN
    priority: 1
"""

# Fixture-A ledger: the same decoys PLUS one block carrying BOTH
# `status: OPEN` and `priority: 1` — the only block that may fire.
_INC3_LEDGER_FIRING = _INC3_LEDGER_DECOYS.replace(
    "backlog:\n",
    "backlog:\n"
    "  - id: L-77\n"
    "    status: OPEN\n"
    "    priority: 1\n",
)

# The seven E4 element keys (INC3 §4 E4 (a)-(g)) — one identifying
# substring per element; wrapped emissions are asserted against a
# whitespace-normalized surface.
_INC3_KEY_A = "govern ALL multi-agent work by it"
_INC3_KEY_B1 = "THE BACKLOG OF RECORD"
_INC3_KEY_B2 = "The orchestrator alone writes it"
_INC3_KEY_C = "the slot config"
_INC3_KEY_D = "reconcile findings against the ledger's `in_flight`"
_INC3_KEY_E1 = "Run PWA per the condensed §1.2"
_INC3_KEY_E2 = "enumerate the LEDGER's"
_INC3_KEY_F = "Report ledger backlog status and await direction."
_INC3_KEY_G = "never as the composition engine"

# The INC2 reconstruct banner contract (consumed blind, asserted as
# the spec's 'INC2 banner contract' key).
_INC3_RECONSTRUCT_BANNER = (
    "> RECONSTRUCTED from committed State.md — the TR-authored "
    "in-flight nuance is the one unrecoverable loss"
)


def _inc3_boot_project(tmp_path, ledger=_INC3_LEDGER_DECOYS):
    """Throwaway boot-fixture project: a structurally green pentad
    skeleton (every table-required section present; the TR body
    carries the 14 keywords; '(none)' placeholders elsewhere — in
    particular the Roadmap carries NO P1 items, the T6 fixture-A
    'Roadmap P1 band EMPTY' requirement) WITH a parsable State
    'Last session | Session 27' row (gate counter substrate:
    expected briefing S28), a CF body marker, and the project's own
    work ledger."""
    root = tmp_path / "proj"
    pentad = root / "pentad"
    tr_body = (
        "Phase A — gather. Phase B — verify. Phase C — write.\n"
        "Phase D — finalize.\n"
        "SELF-INTEGRATE, PROPAGATION CHECKLIST, ANTI-COMPRESSION,\n"
        "SESSION INVENTORY, ASSUMPTION CHALLENGE, DECISION INVENTORY,\n"
        "PERSISTENCE CHECK, EXPORT, CLEANUP, memory.md\n"
    )
    for family in governance_check._TR_FAMILIES:
        sections = governance_check._TR_SECTION_ANCHORS[family]["sections"]
        parts = [f"# {family.upper()}\n"]
        for section in sections:
            if section == "## The Truth Ritual":
                parts.append(f"{section}\n\n{tr_body}\n")
            elif section == "## Carry-Forward":
                parts.append(
                    "## Carry-Forward\n\n"
                    "| Field | Value |\n"
                    "|---|---|\n"
                    "| Date | (unset) |\n"
                    "| Last session | Session 27 |\n"
                    "CF-BODY-MARKER alpha bravo\n\n"
                )
            else:
                parts.append(f"{section}\n\n(none)\n\n")
        _write(
            pentad / governance_check._TR_DOC_PATHS[family],
            "\n".join(parts),
        )
    _write(
        pentad / "handoff" / "Handoff_reference.md",
        "# HANDOFF REFERENCE\n\n## Notes\n\n(none)\n",
    )
    _write(root / ".methodology" / "work-ledger.md", ledger)
    return root, str(pentad)


def _inc3_run_boot(args):
    """Drive `governance_check.py boot ...` by subprocess from the
    project root (INC3 §4 E8: subprocess-driven)."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null")
    # Hermeticity: never let an ambient Veritas source widen the
    # battery inside fixtures.
    env.pop("VERITAS_SOURCE_DIR", None)
    # w2-f7: with the env popped, _find_source() falls through to
    # script-dir/cwd candidates in the LIVE tree; fixture hermeticity
    # therefore also requires their absence — assert it loudly rather
    # than inherit it silently.
    for _cand in ("Veritas.md", "src/Veritas.md", "../src/Veritas.md"):
        assert not os.path.isfile(
            os.path.join(_INC3_PROJECT_ROOT, _cand)
        ), f"live-tree Veritas candidate exists — fixture batteries would widen: {_cand}"
    return subprocess.run(
        [sys.executable, "governance_check.py", "boot", *args],
        cwd=_INC3_PROJECT_ROOT, capture_output=True, text=True, env=env,
    )


def _inc3_segments(stdout):
    """Split boot stdout into (pre, battery, post): the pre-battery
    surface (gate + briefing), the parsed battery JSON, and the tail
    (session line + CF slice + directives-or-deferral). The battery
    JSON is the indent=2 blob between the first bare '{' line and the
    last bare '}' line — well-defined under the specced stage order
    (DIST 4.2 steps 1-6)."""
    lines = stdout.split("\n")
    start = lines.index("{")
    end = max(i for i, ln in enumerate(lines) if ln == "}")
    assert start < end, stdout
    pre = "\n".join(lines[:start])
    battery = json.loads("\n".join(lines[start:end + 1]))
    post = "\n".join(lines[end + 1:])
    return pre, battery, post


def _inc3_norm(text):
    """Whitespace-collapse for wrapped-emission substring asserts."""
    return " ".join(text.split())


def test_inc3_t1_never_absorbs_stale(tmp_path):
    """T1 — never-absorbs-stale (the literal historical bug, seed
    S-P2 regression pin). A stale '# S5 Boot Briefing' carrying a
    poison marker, against a 'Last session | Session 27' State: boot
    --consume must preserve the file byte-identically (--consume is
    inert on gate FAIL), never let the poison reach any output
    surface, print the reconstructed briefing addressed to S28, put
    gate output BEFORE any battery output, and the gate FAIL alone
    must not produce exit 1 (fixture verified HIGH-empty by
    execution)."""
    root, pentad = _inc3_boot_project(tmp_path)
    mem = root / "memory.md"
    mem.write_text(
        "# S5 Boot Briefing\n\nPOISON-MARKER-NEVER-ABSORB stale line\n",
        encoding="utf-8",
    )
    before = mem.read_bytes()

    proc = _inc3_run_boot(
        [pentad, "--project-root", str(root), "--consume"]
    )

    # Preserved: never deleted, byte-identical.
    assert mem.is_file()
    assert mem.read_bytes() == before
    # Never absorbed as truth: the poison reaches NO output surface.
    assert "POISON-MARKER-NEVER-ABSORB" not in proc.stdout
    pre, battery, _post = _inc3_segments(proc.stdout)
    # The gate surfaces at WARN tier (composer downgrade) with the
    # stale-vs-expected diagnosis; no FAIL-form gate line leaks.
    gate_lines = [ln for ln in pre.split("\n")
                  if ln.startswith("WARN [memory-briefing]")]
    assert len(gate_lines) == 1, pre
    # w2-f8: the gate line's diagnostic WORDING is part INC2's
    # implementation freedom, consumed blind here — pin only the
    # composer contract (one WARN-tier gate line, no FAIL leak).
    assert "FAIL [memory-briefing]" not in proc.stdout
    # The reconstruct banner is printed (INC2 banner contract),
    # addressed to the expected session.
    assert _INC3_RECONSTRUCT_BANNER in pre
    assert "# S28 Boot Briefing" in pre
    # Order: gate output precedes ANY battery output.
    assert (proc.stdout.index("WARN [memory-briefing]")
            < proc.stdout.index('"verdict"'))
    # The gate FAIL alone never forces exit 1: HIGH empty -> exit 0.
    assert battery["severity"]["high"] == [], battery["severity"]
    assert proc.returncode == 0


def test_inc3_t2_consume_on_pass(tmp_path):
    """T2 — consume-on-PASS: a fresh '# S28 Boot Briefing' matching
    the fixture State row. Without --consume: body printed, file
    retained byte-identical. With --consume: body printed, file
    deleted by the tool — and deleted at pipeline stage 3, BEFORE
    the stage-4 battery, so the residue WARN must not fire."""
    root, pentad = _inc3_boot_project(tmp_path)
    mem = root / "memory.md"
    mem.write_text(
        "# S28 Boot Briefing\n\nFRESH-BODY-MARKER nuance line\n",
        encoding="utf-8",
    )
    before = mem.read_bytes()

    # Without --consume: printed AND retained.
    proc = _inc3_run_boot([pentad, "--project-root", str(root)])
    pre, _battery, _post = _inc3_segments(proc.stdout)
    assert "PASS [memory-briefing]" in pre
    assert "FRESH-BODY-MARKER" in pre  # body printed, pre-battery
    assert mem.is_file()
    assert mem.read_bytes() == before
    # The PASS path never reconstructs.
    assert "RECONSTRUCTED from committed State.md" not in proc.stdout

    # With --consume: printed, then deleted (the tool's act).
    proc = _inc3_run_boot(
        [pentad, "--project-root", str(root), "--consume"]
    )
    pre, battery, _post = _inc3_segments(proc.stdout)
    assert "PASS [memory-briefing]" in pre
    assert "FRESH-BODY-MARKER" in pre
    assert not mem.exists()
    assert not any("memory.md still exists" in d
                   for d in battery["details"]), battery["details"]


def test_inc3_t3_absent_briefing_reconstructs(tmp_path):
    """T3 — absent-briefing reconstructs: with NO memory.md the gate
    WARN (absent form) prints, the briefing is reconstructed from
    committed State.md (INC2 banner contract + the fixture's CF
    content present), reconstruction WRITES nothing, and battery
    output follows — the session continues through the session line
    and the directives tail (fixture verified HIGH-empty by
    execution -> exit 0)."""
    root, pentad = _inc3_boot_project(tmp_path)
    mem = root / "memory.md"
    assert not mem.exists()

    proc = _inc3_run_boot([pentad, "--project-root", str(root)])
    pre, battery, post = _inc3_segments(proc.stdout)
    warn = [ln for ln in pre.split("\n")
            if ln.startswith("WARN [memory-briefing]")]
    assert len(warn) == 1, pre
    assert "memory.md absent" in warn[0]
    assert _INC3_RECONSTRUCT_BANNER in pre
    assert "# S28 Boot Briefing" in pre
    assert "CF-BODY-MARKER alpha bravo" in pre
    # Printed, not written: reconstruction creates no memory.md.
    assert not mem.exists()
    # Battery output follows the gate; the session continues.
    assert (proc.stdout.index("WARN [memory-briefing]")
            < proc.stdout.index('"verdict"'))
    assert "Session: 28" in post
    assert battery["severity"]["high"] == [], battery["severity"]
    assert proc.returncode == 0


def test_inc3_t4_tiered_exit(tmp_path):
    """T4 — tiered exit. Healthy fixture (HIGH empty, WARN-tier
    findings PRESENT) -> exit 0 with the directive block emitted.
    Broken fixture (required doc removed -> structural HIGH) ->
    exit 1 AND the directive block REPLACED by the one-line deferral
    (E3 step 6). The conditional MED-only -> exit-0 case is omitted:
    INC2's reusable MED recipe is --baseline-keyed and the boot
    surface exposes no baseline channel (E1's pinned argument set) —
    recorded per the §5 pointer; the severity partition itself is
    INC2's oracle."""
    root, pentad = _inc3_boot_project(tmp_path)
    proc = _inc3_run_boot([pentad, "--project-root", str(root)])
    _pre, battery, post = _inc3_segments(proc.stdout)
    # WARN-tier findings present, HIGH empty -> exit 0.
    assert any(d.startswith("WARN") for d in battery["details"])
    assert battery["severity"]["high"] == [], battery["severity"]
    assert proc.returncode == 0
    assert _INC3_KEY_A in _inc3_norm(post)
    assert "directives withheld" not in post

    # Broken fixture: structural HIGH (its OWN dedicated tree).
    root_b, pentad_b = _inc3_boot_project(tmp_path / "broken")
    os.remove(os.path.join(pentad_b, "roadmap", "Roadmap.md"))
    proc = _inc3_run_boot([pentad_b, "--project-root", str(root_b)])
    _pre, battery, post = _inc3_segments(proc.stdout)
    assert battery["severity"]["high"], battery["severity"]
    assert proc.returncode == 1
    # The one-line deferral replaces the directive block.
    assert ("HIGH findings present — disposition first; "
            "directives withheld") in post
    norm_post = _inc3_norm(post)
    assert _INC3_KEY_A not in norm_post
    assert _INC3_KEY_E1 not in norm_post
    assert _INC3_KEY_F not in norm_post
    assert _INC3_KEY_G not in norm_post


def test_inc3_t5_substrate_directives_complete(tmp_path):
    """T5 — substrate-directive completeness (M-ENUM, the
    resolver-backed absorption claim): boot output carries all seven
    E4 element keys (a)-(g), one identifying-substring assert per
    element. (e)/(f) are the two mutually-exclusive DETECTION-KEYED
    branches, so the seven keys are covered across the branch pair:
    a firing-ledger run carries (a)-(e)+(g); a non-firing run
    carries (a)-(d)+(f)+(g)."""
    root_a, pentad_a = _inc3_boot_project(
        tmp_path / "a", ledger=_INC3_LEDGER_FIRING)
    post_a = _inc3_segments(_inc3_run_boot(
        [pentad_a, "--project-root", str(root_a)]).stdout)[2]
    root_b, pentad_b = _inc3_boot_project(tmp_path / "b")
    post_b = _inc3_segments(_inc3_run_boot(
        [pentad_b, "--project-root", str(root_b)]).stdout)[2]
    norm_a, norm_b = _inc3_norm(post_a), _inc3_norm(post_b)
    for key in (_INC3_KEY_A, _INC3_KEY_B1, _INC3_KEY_B2,
                _INC3_KEY_C, _INC3_KEY_D, _INC3_KEY_G):
        assert key in norm_a, key
        assert key in norm_b, key
    assert _INC3_KEY_E1 in norm_a
    assert _INC3_KEY_E2 in norm_a
    assert _INC3_KEY_F in norm_b


def test_inc3_t6_ledger_keyed_p1_branch(tmp_path):
    """T6 — ledger-keyed P1 branch (seed S-cf6 fixture pair,
    mandatory). Fixture A: ONE OPEN+priority-1 ledger block AND a
    Roadmap whose P1 band is EMPTY -> the (e) PWA branch fires
    naming the item, (f) absent — pins LEDGER keying (a surviving
    Roadmap-keyed twin could not fire here). Fixture B: decoys only
    (OPEN+priority-2 and CLOSED+priority-1 — defeating a whole-file
    two-grep conjunction — plus an OPEN+priority-1 block inside
    in_flight:) -> (f) fires, (e) absent, NO decoy id enumerated.
    Post-E11 the same pair pins the battery-internal advisory (its
    conforming 'enumerate .methodology/work-ledger.md' string):
    present in A despite the empty Roadmap P1 band, absent in B. No
    Roadmap-keyed wording survives on the behavior surface
    (R41/R42)."""
    root_a, pentad_a = _inc3_boot_project(
        tmp_path / "a", ledger=_INC3_LEDGER_FIRING)
    proc_a = _inc3_run_boot([pentad_a, "--project-root", str(root_a)])
    _pre, battery_a, post_a = _inc3_segments(proc_a.stdout)
    norm_a = _inc3_norm(post_a)
    assert _INC3_KEY_E1 in norm_a
    assert _INC3_KEY_E2 in norm_a
    assert "L-77" in post_a
    assert _INC3_KEY_F not in norm_a
    for decoy in ("L-78", "L-79", "L-99"):
        assert decoy not in post_a, decoy
    assert any("enumerate .methodology/work-ledger.md" in d
               for d in battery_a["details"]), battery_a["details"]

    root_b, pentad_b = _inc3_boot_project(tmp_path / "b")
    proc_b = _inc3_run_boot([pentad_b, "--project-root", str(root_b)])
    _pre, battery_b, post_b = _inc3_segments(proc_b.stdout)
    norm_b = _inc3_norm(post_b)
    assert _INC3_KEY_F in norm_b
    assert _INC3_KEY_E1 not in norm_b
    assert _INC3_KEY_E2 not in norm_b
    for decoy in ("L-78", "L-79", "L-99"):
        assert decoy not in post_b, decoy
    assert not any("enumerate .methodology/work-ledger.md" in d
                   for d in battery_b["details"]), battery_b["details"]
    # Surviving-twin sweep on the behavior surface (E11 oracles).
    for out in (proc_a.stdout, proc_b.stdout):
        assert "Roadmap P1" not in out
        assert "P1 has items" not in out


def test_inc3_t7_carveout_text(tmp_path):
    """T7 — the E5 carve-out. Source asserts: the R35 pattern
    ('should have been absorbed') and the R9 pattern ('First
    Action') have ZERO matches in gc; the new E5 message literal is
    present exactly once (adjacent string fragments de-fragmented
    before counting). Behavior asserts: T1's fixture battery output
    carries the NEW WARN form, firing on the preserved stale file;
    no boot output line instructs absorbing or deleting memory.md by
    hand (the carved-out instruction forms are gone)."""
    _t7_union = [governance_check.__file__] + sorted(
        glob.glob(os.path.join(_INC2_PROJECT_ROOT, "govcheck", "*.py"))
    )
    src = ""
    for _t7_path in _t7_union:
        with open(_t7_path, encoding="utf-8") as f:
            src += f.read()
    assert src.count("should have been absorbed") == 0  # R35 -> 0
    assert src.count("First Action") == 0               # R9 -> 0
    # Join implicit adjacent-string-literal fragments across line
    # breaks, then count the full E5 message (INC3 §4 E5's exact
    # literal) — exactly once.
    defrag = re.sub(r'"\s*\n\s*"', "", src)
    e5_msg = (
        "memory.md still exists — unconsumed or stale briefing; "
        "consumption is the boot tool's act (gate first; stale files "
        "are preserved). Never absorb or delete it by hand — run: "
        "governance_check.py boot pentad/ --consume"
    )
    assert defrag.count(e5_msg) == 1

    # Behavior: T1's fixture shape — stale briefing, gate FAIL, file
    # preserved -> the battery residue WARN carries the NEW form.
    root, pentad = _inc3_boot_project(tmp_path)
    (root / "memory.md").write_text(
        "# S5 Boot Briefing\n\nstale nuance\n", encoding="utf-8")
    proc = _inc3_run_boot(
        [pentad, "--project-root", str(root), "--consume"])
    _pre, battery, _post = _inc3_segments(proc.stdout)
    assert f"WARN [session-opening]: {e5_msg}" in battery["details"], \
        battery["details"]
    # No boot output line instructs the forbidden manual
    # absorb/delete.
    assert "should have been absorbed" not in proc.stdout
    assert "First Action" not in proc.stdout
    assert "absorb the content" not in proc.stdout


# ---------------------------------------------------------------------------
# L-32 Increment 4 oracles (INC4 §4 — T3 / T6(i) / T7(i) / T7(ii), plus the
# 18g keep-1 abort and the E9 git-clean preflight refusal). Test ids carry
# the inc4 prefix (pytest -k inc4). Fixture discipline: every pentad below
# is a THROWAWAY tmp_path tree with its own State 'Last session' row and its
# own archives — never the live pentad/. Apply runs happen ONLY inside these
# fixture trees (git-initialized where the standalone preflight must pass;
# GIT_CONFIG_GLOBAL=/dev/null for hermetic fixture git). Expected outcomes
# derive from .tmp/governance-port/impl/INC4.md (§0 boundaries, §2 shared
# definitions, §3 E7-E12, §4 scoped tests), never from observed
# implementation behavior.


# Rich N=9 fixture: exactly one candidate per auto/flag rule (18f: two rows)
# and zero 18i emissions. INC4-MARK-* tokens are per-rule verbatim-move
# witnesses.
_INC4_STATE = """# STATE

## Carry-Forward

| Field | Value |
|---|---|
| Last session | Session 9 (2026-01-09) |

## Active Work

- **W-1 GUI polish.** In progress; carry-forward to S10.
- **W-2 Parser cleanup.** COMPLETE, shipped, INC4-MARK-18A.

## Session Learning Log

Session 9 DISCOVERIES:
- **S9:** current learning stays put

Session 8 DISCOVERIES:
- **S8:** aged learning INC4-MARK-18B

## Known Issues

- Stuck modal, RESOLVED (S8): patched, INC4-MARK-18C
- Flicker on resume, still open

## Disposition Precedent Cache

| Pattern | Disposition | Last |
|---|---|---|
| legacy-export INC4-MARK-18D | retire | seed |
| modal-focus | keep | S9 |
"""

_INC4_HANDOFF = """# HANDOFF

## Key Decisions

| # | Decision | Date |
|---|---|---|
| 1 | Adopt pentad INC4-MARK-18F-PRE | Pre-adoption |
| 2 | Backend abstraction INC4-MARK-18F-OLD | 2026-01-01 |
| 3 | Keep GUI default | 2026-01-09 |

## Recent Sessions

### Session 9 — 2026-01-09

Ninth handoff narrative.

### Session 8 — 2026-01-08

Eighth handoff narrative.

### Session 7 — 2026-01-07

Seventh handoff narrative.

### Session 6 — 2026-01-06

Sixth handoff narrative INC4-MARK-18J.
"""

_INC4_HISTORY = """# HISTORY

## Session Archive

### Session 9 — 2026-01-09

Ninth session of record.

---

### Session 4 — 2026-01-04

Fourth session of record INC4-MARK-18G.

## Completed Roadmap Items

- G87 survivor item
"""

_INC4_ROADMAP = """# ROADMAP

## Future Intent

- Keep shipping.

## Backlog

- **R-1 booster [CLOSED S8].** Shipped; INC4-MARK-18E; move at next DMP.
- **R-2 live item.** Open, no closure marker.
"""

_INC4_CONSTITUTION = """# CONSTITUTION

## Rules

Live rule body stays.

### ~~Old Export~~ (RETIRED)

Retired body INC4-MARK-18H line one.
Retired body line two.

### Live Procedure

Still in force.
"""

# T7(ii) variants: a duplicated candidate anchor (identical twin bullets)
# and a keep-1 fixture whose History lacks the session-N entry.
_INC4_STATE_DUP_ANCHOR = _INC4_STATE.replace(
    "- Stuck modal, RESOLVED (S8): patched, INC4-MARK-18C\n"
    "- Flicker on resume, still open",
    "- Dup issue INC4-DUP, RESOLVED (S8): identical twin\n"
    "- Dup issue INC4-DUP, RESOLVED (S8): identical twin",
)
assert _INC4_STATE_DUP_ANCHOR != _INC4_STATE  # replace() must have hit

_INC4_HISTORY_NO_N = """# HISTORY

## Session Archive

### Session 8 — 2026-01-08

Eighth of record.

---

### Session 4 — 2026-01-04

Fourth of record.

## Completed Roadmap Items

- G87 survivor item
"""

_INC4_ROADMAP_NO_BACKLOG = """# ROADMAP

## Future Intent

- Keep shipping.

## Backlog Items

- mislabeled section, the '## Backlog' anchor greps 0
"""

# T6(i) fixture (N=28): the LITERAL historical bug shape — span header
# 'Sessions 1-20' over an archive holding sessions beyond 20 (the E9 dated
# resolver), with rotated-batch max (21) BELOW the archive content max (23)
# so batch-trusting span logic is distinguishable from the generalization.
_INC4_T6_STATE = """# STATE

## Carry-Forward

| Field | Value |
|---|---|
| Last session | Session 28 (2026-06-12) |

## Active Work

- **W-9 rotation port.** In progress; carry-forward to S29.

## Session Learning Log

Session 28 DISCOVERIES:
- **S28:** fresh learning stays put

## Known Issues

- Flicker on resume, still open

## Disposition Precedent Cache

| Pattern | Disposition | Last |
|---|---|---|
| modal-focus | keep | S28 |
"""

_INC4_T6_HANDOFF = """# HANDOFF

## Key Decisions

| # | Decision | Date |
|---|---|---|
| 1 | Keep GUI default | 2026-06-10 |

## Recent Sessions

### Session 28 — 2026-06-12

Twenty-eighth narrative.

### Session 27 — 2026-06-08

Twenty-seventh narrative.

### Session 26 — 2026-06-05

Twenty-sixth narrative.
"""

_INC4_T6_HISTORY = """# HISTORY

## Session Archive

### Session 28 — 2026-06-12

Session of record twenty-eight.

---

### Session 21 — 2026-04-01

Hand-era session twenty-one rotates in this batch.

## Completed Roadmap Items

- G87 survivor item
"""

_INC4_T6_ROADMAP = """# ROADMAP

## Future Intent

- Keep shipping.

## Backlog

- **R-9 live item.** Open, no closure marker.
"""

_INC4_T6_CONSTITUTION = """# CONSTITUTION

## Rules

Live rule body stays.
"""

_INC4_T6_ARCHIVE = """# HISTORY ARCHIVE

> **Role:** Sessions rotated from History.md. Append-only. Never edit existing entries.
> **Holds:** Session Archive (Sessions 1-20).

## Session Archive (Sessions 1-20)

### Session 22 — 2026-05-02

Hand-rotated twenty-two, the residue the old regex never saw.

### Session 23 — 2026-05-03

Hand-rotated twenty-three.
"""


def _inc4_pentad(base, state=None, handoff=None, history=None,
                 roadmap=None, constitution=None, archives=None):
    """Build a throwaway fixture pentad under base; returns str path."""
    pentad = base / "pentad"
    docs = {
        "state": state or _INC4_STATE,
        "handoff": handoff or _INC4_HANDOFF,
        "history": history or _INC4_HISTORY,
        "roadmap": roadmap or _INC4_ROADMAP,
        "constitution": constitution or _INC4_CONSTITUTION,
    }
    for fam, text in docs.items():
        _write(pentad / governance_check._TR_DOC_PATHS[fam], text)
    for fam, text in (archives or {}).items():
        _write(pentad / governance_check._TR_ARCHIVE_PATHS[fam], text)
    return str(pentad)


def _inc4_git_commit_all(pentad):
    """git init + commit the fixture pentad so the E9 standalone
    git-clean preflight sees a clean tree (GIT_CONFIG_GLOBAL nulled
    per the fixture-git rule)."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null")
    for argv in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=inc4", "-c", "user.email=inc4@test",
         "commit", "-qm", "fixture"],
    ):
        proc = subprocess.run(
            ["git", "-C", pentad, *argv],
            capture_output=True, text=True, env=env,
        )
        assert proc.returncode == 0, (argv, proc.stderr)


def _inc4_read(pentad, rel):
    with open(os.path.join(pentad, rel), encoding="utf-8") as f:
        return f.read()


def _inc4_snapshot(pentad):
    """Byte snapshot of every fixture file (git internals excluded —
    the abort-before-write contract governs the pentad docs)."""
    snap = {}
    for root, dirs, files in os.walk(pentad):
        dirs[:] = [d for d in dirs if d != ".git"]
        for fn in files:
            path = os.path.join(root, fn)
            with open(path, "rb") as f:
                snap[os.path.relpath(path, pentad)] = f.read()
    return snap


def test_inc4_t3_one_predicate_identity(tmp_path, monkeypatch):
    """T3 (INC4 §4; E7 invariant (i), E8, E10): ONE predicate by
    identity — the advisory detector and the rotate-anti-bloat
    dry-run surface each obtain candidates by CALLING
    _anti_bloat_candidates (monkeypatch-count), agree on rule-id +
    anchor pairs, and render exactly what the predicate returns
    (fabricated-sentinel arm — parallel candidate logic would not
    reproduce the sentinel). E8's WARN carries the 'run
    rotate-anti-bloat' remediation."""
    pentad = _inc4_pentad(tmp_path)
    real = governance_check._anti_bloat_candidates
    returned = []

    def spy(pentad_dir):
        out = real(pentad_dir)
        returned.append(out)
        return out

    monkeypatch.setattr(
        governance_check, "_anti_bloat_candidates", spy)
    warns = governance_check.check_anti_bloat(pentad)
    assert len(returned) == 1, "detector must call THE predicate"
    report = governance_check.rotate_anti_bloat(pentad, apply=False)
    assert len(returned) == 2, "executor must call THE predicate"
    pairs = [
        [(c["rule"], c["anchor"]) for c in cands]
        for cands, _notes in returned
    ]
    assert pairs[0] == pairs[1]
    assert pairs[0], "fixture must produce candidates"

    cands = returned[0][0]
    warn_lines = [ln for ln in warns
                  if ln.startswith("WARN [anti-bloat]")]
    dry_lines = [ln for ln in report if ln.startswith("DRY-RUN")]
    assert len(warn_lines) == len(cands) == len(dry_lines)
    for c in cands:
        assert any(c["rule"] in ln and c["summary"] in ln
                   for ln in warn_lines), c["rule"]
        assert any(c["rule"] in ln and c["summary"] in ln
                   for ln in dry_lines), c["rule"]
    for ln in warn_lines:
        assert ln.endswith("run rotate-anti-bloat"), ln

    # Sentinel arm: both surfaces render the predicate's OUTPUT.
    sentinel = [{
        "rule": "18c", "source": "state/State.md",
        "anchor": "- sentinel", "summary": "ZZ-INC4-SENTINEL-ZZ",
        "dest": "state", "dest_path": "state/State_archive.md",
        "mode": "auto", "start": 0, "end": 1, "text": "- sentinel",
    }]
    monkeypatch.setattr(
        governance_check, "_anti_bloat_candidates",
        lambda pentad_dir: (list(sentinel), []),
    )
    warns2 = governance_check.check_anti_bloat(pentad)
    w2 = [ln for ln in warns2 if ln.startswith("WARN [anti-bloat]")]
    assert len(w2) == 1 and "ZZ-INC4-SENTINEL-ZZ" in w2[0], warns2
    report2 = governance_check.rotate_anti_bloat(pentad, apply=False)
    d2 = [ln for ln in report2 if ln.startswith("DRY-RUN")]
    assert len(d2) == 1 and "ZZ-INC4-SENTINEL-ZZ" in d2[0], report2


def test_inc4_t3_e12a_history_rotation_remediation(tmp_path):
    """T3 / E12(a): check_history_rotation's WARN steers to the
    installed executor ('run rotate-anti-bloat'); no surviving text
    steers to the superseded rotate_history()."""
    pentad = tmp_path / "pentad"
    entries = "".join(
        f"### Session {k} — 2026-01-{k:02d}\n\nEntry {k}.\n\n"
        for k in range(1, 12)
    )
    _write(pentad / "history" / "History.md",
           "# HISTORY\n\n## Session Archive\n\n" + entries)
    results = governance_check.check_history_rotation(str(pentad))
    warn = [ln for ln in results
            if ln.startswith("WARN [history-rotation]")]
    assert len(warn) == 1, results
    assert "run rotate-anti-bloat" in warn[0], warn[0]
    assert "rotate_history" not in "\n".join(results), results


def test_inc4_t6i_archive_span_header_generalization(
        tmp_path, monkeypatch):
    """T6(i) (INC4 §4; E9 span-header generalization): the literal
    historical bug — an archive span header reading 'Sessions 1-20'
    while the archive holds sessions beyond 20 (hand-rotation
    residue). After an apply that rotates session 21 (batch max 21 <
    archive content max 23), the span end must equal the ACTUAL
    archive session max (23) — not the rotated batch's own max (21)
    and not the stale 20."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    pentad = _inc4_pentad(
        tmp_path, state=_INC4_T6_STATE, handoff=_INC4_T6_HANDOFF,
        history=_INC4_T6_HISTORY, roadmap=_INC4_T6_ROADMAP,
        constitution=_INC4_T6_CONSTITUTION,
        archives={"history": _INC4_T6_ARCHIVE},
    )
    _inc4_git_commit_all(pentad)
    report = governance_check.rotate_anti_bloat(pentad, apply=True)
    assert "PASS [rotate-anti-bloat]: applied 1 move(s)" in report, \
        report
    arch = _inc4_read(
        pentad, governance_check._TR_ARCHIVE_PATHS["history"])
    hist = _inc4_read(
        pentad, governance_check._TR_DOC_PATHS["history"])
    assert "### Session 21" in arch
    assert "### Session 21" not in hist
    actual_max = max(
        int(m.group(1)) for m in re.finditer(
            r"^#{2,3} Session (\d+)", arch, re.MULTILINE))
    assert actual_max == 23
    spans = re.findall(r"Sessions (\d+)-(\d+)\)", arch)
    assert spans, "span header token must survive the apply"
    assert all(int(b) == actual_max for _a, b in spans), spans
    assert "## Session Archive (Sessions 1-23)" in arch, arch[:400]


def test_inc4_t7i_rotate_never_delete(tmp_path, monkeypatch):
    """T7(i) (INC4 §4; §0 boundary 2; §2 VERBATIM-MOVE VERIFICATION
    as oracle): after an apply on a fixture pentad with candidates
    under every live rule, every line removed from any source
    appears VERBATIM in that family's archive destination. Blank
    lines and bare '---' rules are the E9 separator machinery's
    (session-span separator handling + debris cleanup); every other
    removed line must survive. Also pins the by-rule census, 18i's
    stub silence (§0 boundary 1), the §2 provenance marker, the G87
    survivor, the T5 windows, and the post-apply fixed point (the
    SV1 shape on the fixture)."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    pentad = _inc4_pentad(tmp_path)
    _inc4_git_commit_all(pentad)
    pre = {
        fam: _inc4_read(pentad, rel)
        for fam, rel in governance_check._TR_DOC_PATHS.items()
    }
    report = governance_check.rotate_anti_bloat(pentad, apply=True)
    rotate_lines = [ln for ln in report if ln.startswith("ROTATE ")]
    census = Counter(
        ln.split("]: ", 1)[1].split()[0] for ln in rotate_lines)
    assert census == Counter({
        "18f": 2, "18a": 1, "18b": 1, "18c": 1, "18d": 1,
        "18e": 1, "18g": 1, "18h": 1, "18j-local": 1,
    }), census
    assert not any("18i" in ln for ln in report), \
        "18i is a literal stub — NO semantics"
    assert "PASS [rotate-anti-bloat]: applied 10 move(s)" in report, \
        report
    assert not any(ln.startswith("FAIL") for ln in report), report

    post = {}
    arch = {}
    removed_any = False
    for fam, rel in governance_check._TR_DOC_PATHS.items():
        post[fam] = _inc4_read(pentad, rel)
        arch[fam] = _inc4_read(
            pentad, governance_check._TR_ARCHIVE_PATHS[fam])
        dest_lines = arch[fam].split("\n")
        removed = (Counter(pre[fam].split("\n"))
                   - Counter(post[fam].split("\n")))
        for line in removed:
            if not line.strip() or line.strip() == "---":
                continue
            removed_any = True
            assert line in dest_lines, (fam, line)
    assert removed_any, "apply must actually remove source lines"

    # Per-rule verbatim-move witnesses: marker gone from source,
    # present in the family-local archive (destination discipline).
    for marker, fam in (
        ("INC4-MARK-18A", "state"), ("INC4-MARK-18B", "state"),
        ("INC4-MARK-18C", "state"), ("INC4-MARK-18D", "state"),
        ("INC4-MARK-18E", "roadmap"),
        ("INC4-MARK-18F-PRE", "handoff"),
        ("INC4-MARK-18F-OLD", "handoff"),
        ("INC4-MARK-18G", "history"),
        ("INC4-MARK-18H", "constitution"),
        ("INC4-MARK-18J", "handoff"),
    ):
        assert marker not in post[fam], (marker, "still in source")
        assert marker in arch[fam], (marker, "missing from archive")

    # §2 PROVENANCE MARKER, agent rotate-anti-bloat, S<N>=S9.
    for fam in governance_check._TR_DOC_PATHS:
        assert "at S9 by rotate-anti-bloat (verbatim) -->" \
            in arch[fam], fam

    # Kept content stays; the G87 trailing section survives keep-1;
    # T5 windows hold on the fixture.
    assert "- **S9:** current learning stays put" in post["state"]
    assert "- Flicker on resume, still open" in post["state"]
    assert "| modal-focus | keep | S9 |" in post["state"]
    assert "- **R-2 live item.** Open, no closure marker." \
        in post["roadmap"]
    assert "| 3 | Keep GUI default | 2026-01-09 |" in post["handoff"]
    assert "### Live Procedure" in post["constitution"]
    assert "## Completed Roadmap Items" in post["history"]
    assert "- G87 survivor item" in post["history"]
    hist_sessions = re.findall(
        r"^### Session \d+", post["history"], re.MULTILINE)
    assert hist_sessions == ["### Session 9"]
    assert len(re.findall(r"^### Session \d+", post["handoff"],
                          re.MULTILINE)) == 3

    # Fixed point (the SV1 shape): an immediate re-run finds nothing.
    cands, _notes = governance_check._anti_bloat_candidates(pentad)
    assert cands == [], [c["rule"] for c in cands]


def test_inc4_t7ii_duplicated_anchor_abort_before_write(tmp_path):
    """T7(ii) (INC4 §4; E7 (v)): a duplicated candidate anchor is an
    ambiguous removal target — AnchorError raises BEFORE any write;
    every fixture file is byte-identical afterward, on the predicate
    surface and on a full --apply attempt alike."""
    pentad = _inc4_pentad(tmp_path, state=_INC4_STATE_DUP_ANCHOR)
    snap = _inc4_snapshot(pentad)
    with pytest.raises(governance_check.AnchorError) as exc:
        governance_check._anti_bloat_candidates(pentad)
    assert "INC4-DUP" in str(exc.value), str(exc.value)
    with pytest.raises(governance_check.AnchorError):
        governance_check.rotate_anti_bloat(pentad, apply=True)
    assert _inc4_snapshot(pentad) == snap, \
        "abort-before-write violated: fixture bytes changed"


def test_inc4_t7ii_section_anchor_zero_or_multi_abort(tmp_path):
    """E7 (v): zero or multiple section-anchor matches raise
    AnchorError before any write — never a guess. Multi arm: a twin
    '## Known Issues' heading; zero arm: a Roadmap without the
    '## Backlog' anchor."""
    dup = _inc4_pentad(
        tmp_path / "dup",
        state=_INC4_STATE + "\n## Known Issues\n\n- stray twin\n",
    )
    snap_dup = _inc4_snapshot(dup)
    with pytest.raises(governance_check.AnchorError) as exc:
        governance_check.rotate_anti_bloat(dup, apply=True)
    assert "Known Issues" in str(exc.value), str(exc.value)
    assert _inc4_snapshot(dup) == snap_dup

    zero = _inc4_pentad(
        tmp_path / "zero", roadmap=_INC4_ROADMAP_NO_BACKLOG)
    snap_zero = _inc4_snapshot(zero)
    with pytest.raises(governance_check.AnchorError) as exc0:
        governance_check.rotate_anti_bloat(zero, apply=True)
    assert "Backlog" in str(exc0.value), str(exc0.value)
    assert _inc4_snapshot(zero) == snap_zero


def test_inc4_18g_keep1_abort_loud_without_session_n(tmp_path):
    """18g keep-1 (E7 rule row, C8): with no '### Session N' entry
    in History (N=9 from the fixture's own State row), the predicate
    aborts loud — AnchorError naming session 9 — and an apply
    attempt writes nothing."""
    pentad = _inc4_pentad(tmp_path, history=_INC4_HISTORY_NO_N)
    snap = _inc4_snapshot(pentad)
    with pytest.raises(governance_check.AnchorError) as exc:
        governance_check._anti_bloat_candidates(pentad)
    assert "Session 9" in str(exc.value), str(exc.value)
    with pytest.raises(governance_check.AnchorError):
        governance_check.rotate_anti_bloat(pentad, apply=True)
    assert _inc4_snapshot(pentad) == snap


def test_inc4_git_clean_preflight_refusal(tmp_path, monkeypatch):
    """E9 GIT-CLEAN PREFLIGHT + E10 exit wiring: a dirty fixture
    pentad refuses --apply — FAIL report line, zero writes, CLI exit
    1 — while dry-run stays advisory (exit 0, zero writes) on the
    same dirty tree."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    pentad = _inc4_pentad(tmp_path)
    _inc4_git_commit_all(pentad)
    roadmap_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["roadmap"])
    with open(roadmap_path, "a", encoding="utf-8") as f:
        f.write("\n- dirty uncommitted line\n")
    snap = _inc4_snapshot(pentad)

    report = governance_check.rotate_anti_bloat(pentad, apply=True)
    fails = [ln for ln in report
             if ln.startswith("FAIL [rotate-anti-bloat]")]
    assert fails, report
    assert any("refus" in ln.lower() or "dirty" in ln.lower()
               for ln in fails), fails
    assert not any(
        ln.startswith("PASS [rotate-anti-bloat]: applied")
        for ln in report), report
    assert _inc4_snapshot(pentad) == snap, \
        "preflight refusal must write nothing"

    proc = _inc2_run_gc(["rotate-anti-bloat", pentad, "--apply"])
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert _inc4_snapshot(pentad) == snap
    dry = _inc2_run_gc(["rotate-anti-bloat", pentad])
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    assert _inc4_snapshot(pentad) == snap


# --- W3 test-fix regression oracles (w3-f5, w3-f3, w3-f12) ------------------
# Finding evidence: .tmp/governance-port/gate/w3-proof-result.json. Expected
# outcomes derive from INC4.md — §2 ARCHIVE SHELL contract ("Append-only.
# Never edit existing entries."), §2 VERBATIM-MOVE VERIFICATION ("every line
# removed from source must appear verbatim in destination"), §2
# NON-RELOCATABLE GUARD ("Sections carrying the marker are skipped with
# INFO") bound by §3 E7 invariant (ii), and §3 E9's span-header update
# "GENERALIZED to set the span end to the actual archive session max" —
# never from observed implementation behavior.

_INC4_W3F5_BLOCK = (
    "### Session 21 — 2026-04-01\n"
    "\n"
    "Hand-era session twenty-one citing (Sessions 1-10) rotates in this"
    " batch."
)

_INC4_W3F5_HISTORY = f"""# HISTORY

## Session Archive

### Session 28 — 2026-06-12

Session of record twenty-eight.

---

{_INC4_W3F5_BLOCK}

## Completed Roadmap Items

- G87 survivor item
"""

_INC4_W3F5_PREEXISTING = (
    "### Session 22 — 2026-05-02\n"
    "\n"
    "Hand-rotated twenty-two whose body cites (Sessions 1-5) verbatim —\n"
    "append-only, never edited."
)

_INC4_W3F5_ARCHIVE = f"""# HISTORY ARCHIVE

> **Role:** Sessions rotated from History.md. Append-only. Never edit existing entries.
> **Holds:** Session Archive (Sessions 1-20).

## Session Archive (Sessions 1-20)

{_INC4_W3F5_PREEXISTING}

### Session 23 — 2026-05-03

Hand-rotated twenty-three.
"""


def test_inc4_w3f5_span_bump_never_edits_entries(tmp_path, monkeypatch):
    """w3-f5 regression — THE LITERAL BUG SHAPE (INC4 §2 archive
    contract 'Append-only. Never edit existing entries.'; §2
    VERBATIM-MOVE VERIFICATION; §3 E9 span-header generalization;
    T6(i)): an archive whose span header understates ('Sessions 1-20')
    AND whose pre-existing entry body cites '(Sessions 1-5)', receiving
    a rotated block that itself cites '(Sessions 1-10)'. Post-apply the
    HEADER span end equals the actual archive session max (23) at both
    genuine header sites, while the pre-existing entry body and the
    just-appended block are byte-untouched — the span bump is scoped to
    span headers, never to entry bodies."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    pentad = _inc4_pentad(
        tmp_path, state=_INC4_T6_STATE, handoff=_INC4_T6_HANDOFF,
        history=_INC4_W3F5_HISTORY, roadmap=_INC4_T6_ROADMAP,
        constitution=_INC4_T6_CONSTITUTION,
        archives={"history": _INC4_W3F5_ARCHIVE},
    )
    _inc4_git_commit_all(pentad)
    report = governance_check.rotate_anti_bloat(pentad, apply=True)
    assert "PASS [rotate-anti-bloat]: applied 1 move(s)" in report, report
    assert not any(ln.startswith("FAIL") for ln in report), report

    arch = _inc4_read(
        pentad, governance_check._TR_ARCHIVE_PATHS["history"])
    hist = _inc4_read(
        pentad, governance_check._TR_DOC_PATHS["history"])
    assert "### Session 21" in arch
    assert "### Session 21" not in hist

    # (a) Both genuine span-header sites bumped to the ACTUAL archive
    # session max (23, not the rotated batch's own 21, not the stale
    # 20); the stale residue is gone.
    actual_max = max(
        int(m.group(1)) for m in re.finditer(
            r"^#{2,3} Session (\d+)", arch, re.MULTILINE))
    assert actual_max == 23
    assert "## Session Archive (Sessions 1-23)" in arch, arch[:400]
    assert "> **Holds:** Session Archive (Sessions 1-23)." in arch, \
        arch[:400]
    assert "Sessions 1-20)" not in arch

    # (b) The pre-existing archived entry body is byte-untouched —
    # 'Append-only. Never edit existing entries.' — its '(Sessions
    # 1-5)' citation survives verbatim.
    assert _INC4_W3F5_PREEXISTING in arch
    assert arch.count("(Sessions 1-5)") == 1

    # (c) The just-appended block landed VERBATIM (§2 VERBATIM-MOVE) —
    # its own '(Sessions 1-10)' citation untouched.
    assert _INC4_W3F5_BLOCK in arch
    assert arch.count("(Sessions 1-10)") == 1


_INC4_W3F3_STATE_HDR = _INC4_STATE.replace(
    "## Known Issues\n",
    "## Known Issues\n"
    "<!-- NON-RELOCATABLE: operator-pinned — keep issues in place -->\n",
)
assert _INC4_W3F3_STATE_HDR != _INC4_STATE  # replace() must have hit

_INC4_W3F3_STATE_SPAN = _INC4_STATE.replace(
    "- Stuck modal, RESOLVED (S8): patched, INC4-MARK-18C\n",
    "- Stuck modal, RESOLVED (S8): patched, INC4-MARK-18C\n"
    "  <!-- NON-RELOCATABLE: pinned issue stays -->\n",
)
assert _INC4_W3F3_STATE_SPAN != _INC4_STATE  # replace() must have hit


def test_inc4_w3f3_non_relocatable_header_marker_section_grain(tmp_path):
    """w3-f3 regression — THE VJ REPRO (INC4 §2 NON-RELOCATABLE GUARD:
    'Sections carrying the marker are skipped with INFO'; §3 E7
    invariant (ii)): the marker placed per the documented convention —
    immediately after the scanned '## Known Issues' header, between the
    heading and the first candidate block — yields ZERO candidates from
    that section plus the INFO skip note. Section-grain, never
    file-grain: every other State.md-scanned rule still emits."""
    pentad = _inc4_pentad(tmp_path, state=_INC4_W3F3_STATE_HDR)
    cands, notes = governance_check._anti_bloat_candidates(pentad)
    rules = {c["rule"] for c in cands}
    assert "18c" not in rules, \
        sorted((c["rule"], c["summary"]) for c in cands)
    assert not any("INC4-MARK-18C" in c["text"] for c in cands)
    assert any("INFO" in n and "NON-RELOCATABLE" in n for n in notes), \
        notes
    # Section-grain, never file/pentad-grain — the unmarked sections'
    # rules all still emit.
    assert {"18a", "18b", "18d", "18e", "18g"} <= rules, sorted(rules)


def test_inc4_w3f3_non_relocatable_in_span_marker_honored(tmp_path):
    """w3-f3 companion — the in-span placement stays honored (INC4 §2
    NON-RELOCATABLE GUARD; the pre-fix behavior the section-grain fix
    must not lose): a marker INSIDE the section's only RESOLVED entry
    keeps 18c out of the candidate set with the INFO skip note, while
    every other rule still emits."""
    pentad = _inc4_pentad(tmp_path, state=_INC4_W3F3_STATE_SPAN)
    cands, notes = governance_check._anti_bloat_candidates(pentad)
    rules = {c["rule"] for c in cands}
    assert "18c" not in rules, \
        sorted((c["rule"], c["summary"]) for c in cands)
    assert not any("INC4-MARK-18C" in c["text"] for c in cands)
    assert any("INFO" in n and "NON-RELOCATABLE" in n for n in notes), \
        notes
    assert {"18a", "18b", "18d", "18e", "18g"} <= rules, sorted(rules)


_INC4_W3F12_DUP = "  INC4-W3F12-DUP shared continuation payload"
_INC4_W3F12_TRIP = "INC4-W3F12-TRIP within-block payload"

_INC4_W3F12_STATE = _INC4_STATE.replace(
    "- Stuck modal, RESOLVED (S8): patched, INC4-MARK-18C\n",
    "- Stuck modal, RESOLVED (S8): patched, INC4-MARK-18C\n"
    f"{_INC4_W3F12_DUP}\n"
    "- Broken export, RESOLVED (S7): also patched\n"
    f"{_INC4_W3F12_DUP}\n",
)
assert _INC4_W3F12_STATE != _INC4_STATE  # replace() must have hit

_INC4_W3F12_HISTORY = _INC4_HISTORY.replace(
    "Fourth session of record INC4-MARK-18G.\n",
    "Fourth session of record INC4-MARK-18G.\n"
    + (_INC4_W3F12_TRIP + "\n") * 3,
)
assert _INC4_W3F12_HISTORY != _INC4_HISTORY  # replace() must have hit


def test_inc4_w3f12_t7i_verbatim_move_multiset_grade(
        tmp_path, monkeypatch):
    """w3-f12 — T7(i) strengthened to MULTISET grade (INC4 §2
    VERBATIM-MOVE VERIFICATION, 'every line removed from source must
    appear verbatim in destination', read as a multiset: N removed
    copies demand N landed copies): the fixture removes one line TWICE
    across two 18c blocks and another line THRICE within one 18g block;
    per family, the destination must GAIN at least each removed line's
    removed count — count-aware, not membership."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    pentad = _inc4_pentad(
        tmp_path, state=_INC4_W3F12_STATE, history=_INC4_W3F12_HISTORY)
    _inc4_git_commit_all(pentad)

    def arch_counter(fam):
        path = os.path.join(
            pentad, governance_check._TR_ARCHIVE_PATHS[fam])
        if not os.path.exists(path):
            return Counter()
        with open(path, encoding="utf-8") as f:
            return Counter(f.read().split("\n"))

    pre = {fam: _inc4_read(pentad, rel)
           for fam, rel in governance_check._TR_DOC_PATHS.items()}
    pre_arch = {fam: arch_counter(fam)
                for fam in governance_check._TR_DOC_PATHS}
    report = governance_check.rotate_anti_bloat(pentad, apply=True)
    assert not any(ln.startswith("FAIL") for ln in report), report
    assert any(ln.startswith("PASS [rotate-anti-bloat]: applied")
               for ln in report), report

    dup_lines_verified = 0
    removed_by_fam = {}
    for fam, rel in governance_check._TR_DOC_PATHS.items():
        post = _inc4_read(pentad, rel)
        removed = (Counter(pre[fam].split("\n"))
                   - Counter(post.split("\n")))
        gained = arch_counter(fam) - pre_arch[fam]
        removed_by_fam[fam] = removed
        for line, count in removed.items():
            if not line.strip() or line.strip() == "---":
                continue  # the E9 separator machinery's lines
            assert gained[line] >= count, \
                (fam, line, count, gained[line])
            if count > 1:
                dup_lines_verified += 1
    # The count arm really fired: the planted duplicates were removed
    # at multiplicity (a membership-grade oracle cannot see these).
    assert removed_by_fam["state"][_INC4_W3F12_DUP] == 2
    assert removed_by_fam["history"][_INC4_W3F12_TRIP] == 3
    assert dup_lines_verified >= 2


# ---------------------------------------------------------------------------
# L-32 INC5-E12 — per-entry TR cap oracle (T1-T12). Fixtures are throwaway
# tmp_path pentads; the live pentad/ is never read. Name binding (INC5 V3
# selection contract): T1/T2 function names contain 'anti_compression',
# T3-T12 contain 'tr_entry_cap'. Cap literals in the oracle strings pin
# the 2026-07-01 binding measurement (RATIFIED; record at
# .tmp/governance-port/impl/w4-measurement.txt) — _TR_ENTRY_CAPS in
# governance_check.py is the sole live source of the cap values.
# ---------------------------------------------------------------------------

_INC5_EXEMPT_TITLES = ("Carry-Forward", "Active Work", "Metrics")

_INC5_CAP_DOCTRINE = "one best-effort trim, then ACCEPT (never iterate)"

_INC5_SKIP_LINE = (
    "INFO [tr-entry-caps]: session counter unavailable — skipped")


def _inc5_state_doc(sections):
    """Compose a State.md text from (title, body_line_count) pairs."""
    parts = ["# STATE", ""]
    for title, body_lines in sections:
        parts.append(f"## {title}")
        parts.extend(
            f"{title} body line {i}." for i in range(body_lines))
    return "\n".join(parts) + "\n"


def _inc5_ac_dirs(base, before_sections, after_sections):
    """Before/after trees for check_anti_compression fixtures."""
    before = base / "before"
    after = base / "after"
    _write(before / "state" / "State.md",
           _inc5_state_doc(before_sections))
    _write(after / "state" / "State.md",
           _inc5_state_doc(after_sections))
    return str(before), str(after)


def _inc5_cap_pentad(base, last_session="Session 28 (2026-07-01)",
                     state_extra=""):
    """Minimal cap-check pentad: a State.md whose Carry-Forward table
    carries the one 'Last session' row (the _read_last_session seam),
    and nothing else — every other primary is deliberately absent
    (absence is not an error for the extractors)."""
    pentad = base / "pentad"
    _write(
        pentad / "state" / "State.md",
        "# STATE\n"
        + state_extra
        + "\n## Carry-Forward\n\n"
          "| Field | Value |\n"
          "|---|---|\n"
        + f"| Last session | {last_session} |\n",
    )
    return pentad


def _inc5_history_doc(session_n, body_lines):
    """History.md whose '### Session N' entry is exactly
    1 + body_lines physical lines (heading through EOF)."""
    return (
        "# HISTORY\n\n## Session Archive\n\n"
        f"### Session {session_n} — fixture entry\n"
        + "history entry line.\n" * body_lines
    )


def _inc5_handoff_doc(session_n, sml_lines, kd_rows, rs_body_lines):
    """Handoff.md whose D-3 union for session N is exactly
    sml_lines + kd_rows + (1 + rs_body_lines) physical lines; one
    prior-session SML line and one prior-session KD row prove the
    session-N key does the selecting."""
    prior = session_n - 1
    parts = [
        "# HANDOFF", "", "## Session Model Log", "",
        f"Session {prior}: prior-session model line",
    ]
    parts.extend(
        f"Session {session_n}: fixture model line {i}"
        for i in range(sml_lines))
    parts += [
        "", "## Key Decisions", "",
        "| Decision | Status |",
        "|---|---|",
        f"| old decision (S{prior}) | kept |",
    ]
    parts.extend(
        f"| fixture decision {i} (S{session_n}) | kept |"
        for i in range(kd_rows))
    parts += ["", "## Recent Sessions", "",
              f"### Session {session_n} — fixture entry"]
    parts.extend(f"entry line {i}." for i in range(rs_body_lines))
    return "\n".join(parts) + "\n"


def test_inc5_t1_anti_compression_c4_deadlock_exempt_shrink(tmp_path):
    """INC5 T1 — the C4-deadlock literal pin (Disposition 2): the
    three REPLACE-exempt State sections shrink hard while the SLL is
    appended and the doc's NET line count DECREASES; ZERO
    WARN [step15] for State.md and ZERO WARN [step18] naming an
    exempt section (a bare zero-anti-compression-FAIL assertion would
    be vacuous — step14 is the only FAIL form)."""
    before, after = _inc5_ac_dirs(
        tmp_path,
        [("Carry-Forward", 20), ("Active Work", 20), ("Metrics", 20),
         ("Session Learning Log", 5)],
        [("Carry-Forward", 3), ("Active Work", 3), ("Metrics", 3),
         ("Session Learning Log", 20)],
    )
    # Executed-fixture verification: the deadlock shape really holds
    # — a net whole-doc decrease with the growth confined to the SLL.
    b_doc = (tmp_path / "before" / "state" / "State.md").read_text()
    a_doc = (tmp_path / "after" / "state" / "State.md").read_text()
    assert len(a_doc.split("\n")) < len(b_doc.split("\n"))

    results = governance_check.check_anti_compression(before, after)
    assert not any(
        r.startswith("WARN [step15] state/State.md") for r in results
    ), results
    step18_exempt = [
        r for r in results
        if r.startswith("WARN [step18]")
        and any(f"'{title}'" in r for title in _INC5_EXEMPT_TITLES)
    ]
    assert step18_exempt == [], results
    # Structure untouched, so the sole FAIL form stays silent too.
    assert not any(r.startswith("FAIL") for r in results), results


def test_inc5_t2_anti_compression_floor_guard_regression(tmp_path):
    """INC5 T2 — floor-guard regression: the E8 exemption is
    surgical. (a) A NON-exempt section shrunk >20% still draws
    WARN [step18], and the doc-level WARN [step15] still fires when
    the shrink is outside the exempt set; (b) a removed header — an
    exempt section's own — still draws FAIL [step14] (header presence
    is STRUCTURE; the sole FAIL form intact)."""
    # (a) non-exempt shrink >20% -> step18 + step15 both survive.
    before, after = _inc5_ac_dirs(
        tmp_path / "shrink",
        [("Carry-Forward", 20), ("Active Work", 20), ("Metrics", 20),
         ("Session Learning Log", 20)],
        [("Carry-Forward", 3), ("Active Work", 3), ("Metrics", 3),
         ("Session Learning Log", 5)],
    )
    results = governance_check.check_anti_compression(before, after)
    assert any(
        r.startswith(
            "WARN [step18] state/State.md: 'Session Learning Log' shrank")
        for r in results), results
    assert any(
        r.startswith("WARN [step15] state/State.md: line count decreased")
        for r in results), results
    # ... while the exempt sections' own >20% shrink stays unnamed.
    assert not any(
        r.startswith("WARN [step18]")
        and any(f"'{t}'" in r for t in _INC5_EXEMPT_TITLES)
        for r in results), results

    # (b) removed EXEMPT header -> FAIL [step14] survives.
    before2, after2 = _inc5_ac_dirs(
        tmp_path / "header",
        [("Carry-Forward", 5), ("Active Work", 5), ("Metrics", 5)],
        [("Active Work", 5), ("Metrics", 5)],
    )
    results2 = governance_check.check_anti_compression(before2, after2)
    assert ("FAIL [step14] state/State.md: header 'Carry-Forward' "
            "missing after refresh") in results2, results2


def test_inc5_t3_tr_entry_cap_over_cap_one_warn_under_cap_zero(tmp_path):
    """INC5 T3 — an over-cap charged entry draws exactly ONE
    WARN [tr-entry-caps] for its key, in the E4 shape with the
    trailing doctrine clause; the under-cap twin draws ZERO lines
    (the all-clear charged path is silent). Handoff exercises the D-3
    union grammar (RS entry + SML lines + (SNN)-stamped KD rows) at
    the binding 520t cap; Last session = Session 28 (== floor:
    charged)."""
    over = _inc5_cap_pentad(tmp_path / "over")
    _write(over / "handoff" / "Handoff.md",
           _inc5_handoff_doc(28, 3, 10, 29))  # union 43 lines = 559t
    results = governance_check.check_tr_entry_caps(str(over))
    assert results == [
        "WARN [tr-entry-caps] handoff: S28 entry ~559t > cap 520t — "
        + _INC5_CAP_DOCTRINE
    ], results

    under = _inc5_cap_pentad(tmp_path / "under")
    _write(under / "handoff" / "Handoff.md",
           _inc5_handoff_doc(28, 1, 2, 19))   # union 23 lines = 299t
    assert governance_check.check_tr_entry_caps(str(under)) == []


def test_inc5_t4_tr_entry_cap_grandfather_floor(tmp_path):
    """INC5 T4 — grandfather floor S28: the identical over-cap shape,
    keyed S27 with 'Last session | Session 27', draws ZERO cap WARNs
    — one PASS noting grandfathering (fixture-only over-floor case:
    §2 W8 arithmetic shows no live entry can exercise this)."""
    pentad = _inc5_cap_pentad(
        tmp_path, last_session="Session 27 (2026-05-28 → 2026-06-10)")
    _write(pentad / "handoff" / "Handoff.md",
           _inc5_handoff_doc(27, 3, 10, 29))  # S27 union 43 = 559t
    results = governance_check.check_tr_entry_caps(str(pentad))
    assert not any(r.startswith("WARN") for r in results), results
    assert not any(r.startswith("FAIL") for r in results), results
    assert len(results) == 1 and results[0].startswith(
        "PASS [tr-entry-caps]"), results


def test_inc5_t5_tr_entry_cap_never_fail_any_path(tmp_path):
    """INC5 T5 — NEVER-FAIL on any axis: missing State.md, missing
    pentad dir entirely, unparseable counter, absent charged
    primaries, and a handoff+history+aggregate triple over-cap — no
    result line ever starts FAIL; the broken-counter paths emit the
    exact INFO skip line (never a structural co-trip)."""
    # (a) State.md absent.
    empty = tmp_path / "a" / "pentad"
    empty.mkdir(parents=True)
    res_a = governance_check.check_tr_entry_caps(str(empty))
    assert res_a == [_INC5_SKIP_LINE]
    # (b) pentad dir absent entirely.
    res_b = governance_check.check_tr_entry_caps(
        str(tmp_path / "b" / "pentad"))
    assert res_b == [_INC5_SKIP_LINE]
    # (c) counter row present but unparseable.
    broken = _inc5_cap_pentad(tmp_path / "c", last_session="TBD")
    res_c = governance_check.check_tr_entry_caps(str(broken))
    assert res_c == [_INC5_SKIP_LINE]
    # (d) charged session, every charged primary absent (absence is
    # not an error; measured 0).
    bare = _inc5_cap_pentad(tmp_path / "d")
    res_d = governance_check.check_tr_entry_caps(str(bare))
    assert res_d == []
    # (e) per-key WARNs plus the same-shape aggregate WARN — binding
    # caps 520/1950/3250 — and still no FAIL anywhere.
    over = _inc5_cap_pentad(tmp_path / "e")
    _write(over / "handoff" / "Handoff.md",
           _inc5_handoff_doc(28, 3, 10, 29))   # 559t > 520t
    _write(over / "history" / "History.md",
           _inc5_history_doc(28, 259))         # 260 lines = 3380t > 1950t
    res_e = governance_check.check_tr_entry_caps(str(over))
    assert sorted(r.split(":")[0] for r in res_e) == sorted([
        "WARN [tr-entry-caps] handoff",
        "WARN [tr-entry-caps] history",
        "WARN [tr-entry-caps] aggregate",
    ]), res_e
    assert ("WARN [tr-entry-caps] aggregate: S28 entry ~3939t > cap "
            "3250t — " + _INC5_CAP_DOCTRINE) in res_e, res_e
    for res in (res_a, res_b, res_c, res_d, res_e):
        assert not any(line.startswith("FAIL") for line in res), res


def test_inc5_t6_tr_entry_cap_fresh_entry_isolation(tmp_path):
    """INC5 T6 — caps charge the FRESH entry, never the whole doc: a
    fat pre-S28 archive body beside a thin S28 entry draws ZERO
    lines (whole doc ~5000t, far over every cap — a whole-doc-charging
    bug WARNs here); a thin doc that IS one fat S28 entry draws the
    one WARN (binding history cap 1950t)."""
    fat_archive = _inc5_cap_pentad(tmp_path / "fat-archive")
    _write(
        fat_archive / "history" / "History.md",
        "# HISTORY\n\n## Session Archive\n\n"
        "### Session 20 — fat grandfathered body\n"
        + "archive filler line.\n" * 400
        + "\n### Session 28 — thin fresh entry\n"
        + "fresh line.\n" * 8,
    )
    assert governance_check.check_tr_entry_caps(str(fat_archive)) == []

    thin_doc = _inc5_cap_pentad(tmp_path / "thin-doc")
    _write(thin_doc / "history" / "History.md",
           _inc5_history_doc(28, 159))  # entry 160 lines = 2080t
    results = governance_check.check_tr_entry_caps(str(thin_doc))
    assert results == [
        "WARN [tr-entry-caps] history: S28 entry ~2080t > cap 1950t — "
        + _INC5_CAP_DOCTRINE
    ], results


def test_inc5_t7_tr_entry_cap_severity_present_non_high():
    """INC5 T7 — severity closure (E5's pin): the 'tr-entry-caps'
    _CHECK_SEVERITY entry EXISTS (a missing key would ride the
    unmapped->HIGH fail-safe onto the exit-1 path) and is NOT the
    HIGH tier."""
    assert "tr-entry-caps" in governance_check._CHECK_SEVERITY
    assert governance_check._CHECK_SEVERITY["tr-entry-caps"] != "HIGH"
    # The lookup seam agrees — no unmapped fallback in play.
    assert governance_check._severity_for("tr-entry-caps") != "HIGH"


def test_inc5_t8_tr_entry_cap_aging_exemption_activation(tmp_path):
    """INC5 T8 — aging-exemption activation: the REAL emitted cap
    WARN (not a synthesized twin) recurring at inherited runs >= 3
    and at runs=99 never escalates through _postprocess_warns (INC2's
    API consumed, nothing re-implemented), while the control non-cap
    WARN at the same runs escalates per INC2's contract."""
    pentad = _inc5_cap_pentad(tmp_path)
    _write(pentad / "history" / "History.md",
           _inc5_history_doc(28, 159))  # 2080t > 1950t
    results = governance_check.check_tr_entry_caps(str(pentad))
    assert len(results) == 1 and results[0].startswith(
        "WARN [tr-entry-caps]"), results
    warn = results[0]
    sig = governance_check._warn_signature(warn)
    threshold = governance_check._WARN_AGING_THRESHOLD
    for runs in (threshold, 99):
        out = governance_check._postprocess_warns(
            [warn], {sig: {"first_seen": "S1", "runs": runs}})
        assert warn in out, (runs, out)
        assert not any(
            line.startswith("FAIL") for line in out), (runs, out)
    # Control: the same machinery DOES escalate a non-cap WARN at the
    # same runs — the class exemption, not a dead counter, protects
    # the cap class.
    control = warn.replace("[tr-entry-caps]", "[glossary]", 1)
    control_sig = governance_check._warn_signature(control)
    out = governance_check._postprocess_warns(
        [control], {control_sig: {"first_seen": "S1",
                                  "runs": threshold}})
    assert any(line.startswith("FAIL [glossary]: AGED WARN")
               for line in out), out
    assert control not in out


def test_inc5_t9_tr_entry_cap_aggregate_zero_sum():
    """INC5 T9 — D-6 zero-sum invariant: aggregate == state + handoff
    + history; roadmap is UNCAPPED and has no key at all (D-2)."""
    caps = governance_check._TR_ENTRY_CAPS
    assert caps["aggregate"] == (
        caps["state"] + caps["handoff"] + caps["history"])
    assert "roadmap" not in caps


def test_inc5_t10_tr_entry_cap_rollback_exempt_declaration():
    """INC5 T10 — the E7 declaration: exactly the one-member
    frozenset. Type pinned separately because set == frozenset
    compares equal — a mutable declaration would silently pass a bare
    equality check."""
    declared = governance_check._ROLLBACK_EXEMPT_WARN_CLASSES
    assert isinstance(declared, frozenset), type(declared)
    assert declared == frozenset({"tr-entry-caps"})


def test_inc5_t11_tr_entry_cap_synopsis_agreement(tmp_path):
    """INC5 T11 — the E4 agreement sub-check keeps the E10 Synopsis
    rows dict-GOVERNED: a State cap row whose leading integer
    disagrees with _TR_ENTRY_CAPS draws the one same-class drift
    WARN; the agreeing row (binding 780) is silence."""
    drift_row = ("> **TR entry cap:** 781 tokens/session "
                 "(_TR_ENTRY_CAPS['state']; rule 18i)\n")
    drift = _inc5_cap_pentad(tmp_path / "drift", state_extra=drift_row)
    results = governance_check.check_tr_entry_caps(str(drift))
    assert results == [
        "WARN [tr-entry-caps] state: Synopsis cap row disagrees "
        "with _TR_ENTRY_CAPS"
    ], results

    agree_row = ("> **TR entry cap:** 780 tokens/session "
                 "(_TR_ENTRY_CAPS['state']; rule 18i)\n")
    agree = _inc5_cap_pentad(tmp_path / "agree", state_extra=agree_row)
    assert governance_check.check_tr_entry_caps(str(agree)) == []


def test_inc5_t12_tr_entry_cap_registered_both_batteries(
        tmp_path, monkeypatch):
    """INC5 T12 — E6 registration on BOTH battery surfaces:
    check_debrief_mechanical and check_session_opening each surface
    the cap check's OWN [tr-entry-caps] emission (the grandfather
    PASS line — deliberately NOT the crash-isolation wrappers' tag,
    which would satisfy a bare substring probe) on the same
    fixture."""
    monkeypatch.delenv("VERITAS_SOURCE_DIR", raising=False)
    pentad = _inc2_green_pentad(tmp_path)
    state_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["state"])
    with open(state_path, encoding="utf-8") as f:
        state = f.read()
    patched = state.replace(
        "| Date | (unset) |",
        "| Date | (unset) |\n| Last session | Session 27 (fixture) |",
        1,
    )
    assert patched != state  # the seam row landed in the fixture
    with open(state_path, "w", encoding="utf-8") as f:
        f.write(patched)

    debrief = governance_check.check_debrief_mechanical(pentad)
    assert any(line.startswith("PASS [tr-entry-caps]")
               for line in debrief), \
        [line for line in debrief if "tr-entry-caps" in line]

    parsed = json.loads(governance_check.check_session_opening(pentad))
    details = parsed["details"]
    assert any(line.startswith("PASS [tr-entry-caps]")
               for line in details), \
        [line for line in details if "tr-entry-caps" in line]


def test_inc5_tr_entry_cap_unreadable_primary_info_skip(
        tmp_path, monkeypatch):
    """INC5 w4-f3 regression — an undecodable charged family file
    (the VJ shape: non-UTF-8 bytes in handoff/Handoff_archive.md,
    read on the charged path by the handoff extractor's family
    sweep) never crashes the cap check: charged session (S30 >=
    floor S28), ONE INFO [tr-entry-caps] skip line — never WARN,
    never FAIL — and the battery surface emits NO crash-wrapper
    line starting 'FAIL [tr-entry-caps]'."""
    monkeypatch.delenv("VERITAS_SOURCE_DIR", raising=False)
    pentad = _inc5_cap_pentad(tmp_path, last_session="Session 30")
    archive = pentad / "handoff" / "Handoff_archive.md"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(b"\xff\xfe\x80")  # undecodable as UTF-8

    # (a) Direct surface: raises nothing (a propagating
    # UnicodeDecodeError reds this test at the call itself) and
    # returns exactly the one INFO-tier skip line.
    results = governance_check.check_tr_entry_caps(str(pentad))
    assert len(results) == 1, results
    assert results[0].startswith("INFO [tr-entry-caps]"), results
    assert "skipped" in results[0], results

    # (b) Battery surface: the crash-isolation wrapper has nothing
    # to catch — no FAIL-tier line carrying the cap class tag.
    parsed = json.loads(
        governance_check.check_session_opening(str(pentad)))
    details = parsed["details"]
    assert not any(
        line.startswith("FAIL [tr-entry-caps]") for line in details
    ), [line for line in details if "tr-entry-caps" in line]
    # Vacuity guard: the cap check really ran on this surface —
    # its own INFO skip emission is present in the details.
    assert any(
        line.startswith("INFO [tr-entry-caps]") for line in details
    ), [line for line in details if "tr-entry-caps" in line]


# =====================================================================
# --- L-32 INC6-E17 (W5-TESTS-A): the core-transaction battery --------
# Fixtures are tmp_path COPYTREE pentads (copies of the live pentad/)
# inside throwaway git repos (GIT_CONFIG_GLOBAL=/dev/null); the live
# tree is never written. Expected outcomes derive from INC6.md
# (E1/E2/E3/E4/E5 blocks + section-4 boundaries), never from observed
# code behavior.
# =====================================================================


_INC6_REAL_PENTAD = os.path.join(_INC2_PROJECT_ROOT, "pentad")


def _inc6_env(monkeypatch):
    """Fixture-git hermeticity: null global/system git config, no
    ambient Veritas source."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    monkeypatch.delenv("VERITAS_SOURCE_DIR", raising=False)


def _inc6_git(proj, *argv):
    proc = subprocess.run(
        ["git", "-C", proj, *argv], capture_output=True, text=True,
        env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null",
                 GIT_CONFIG_SYSTEM="/dev/null"),
    )
    assert proc.returncode == 0, (argv, proc.stderr)
    return proc


def _inc6_read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _inc6_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _inc6_tree_bytes(root):
    """Byte snapshot of every file under root, .git/.tmp excluded —
    the restore-totality oracle."""
    snap = {}
    for r, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", ".tmp")]
        for fn in files:
            p = os.path.join(r, fn)
            with open(p, "rb") as f:
                snap[os.path.relpath(p, root)] = f.read()
    return snap


def _inc6_drain_h3_entries(primary, archive, keep=0):
    """Fixture prep: move '### Session N' entries (all but the `keep`
    newest) primary -> archive, verbatim. Compensates for the
    step14/anti-bloat rotation pincer (reported W5-TESTS-A defect):
    the clean path is only reachable when the in-transaction rotation
    finds zero candidates, so the entries that would AGE at S{N+1}
    are pre-drained by hand."""
    lines = _inc6_read(primary).split("\n")
    heads = [(i, int(m.group(1))) for i, ln in enumerate(lines)
             for m in [re.match(r"^### Session (\d+)\b", ln)] if m]
    keep_sessions = {s for _, s in sorted(
        heads, key=lambda t: -t[1])[:keep]}
    moved_blocks = []
    for i, sess in sorted(heads, key=lambda t: -t[0]):
        if sess in keep_sessions:
            continue
        end = len(lines)
        for j in range(i + 1, len(lines)):
            if lines[j].startswith(("### ", "## ")):
                end = j
                break
        moved_blocks.append("\n".join(lines[i:end]).rstrip("\n"))
        del lines[i:end]
    _inc6_write(primary, "\n".join(lines))
    if moved_blocks:
        _inc6_write(archive, _inc6_read(archive).rstrip("\n") + "\n\n"
                    + "\n\n".join(reversed(moved_blocks)) + "\n")


def _inc6_drain_sll_blocks(state_path, archive_path):
    """Fixture prep: move every 'Session N DISCOVERIES:' block out of
    the State primary (same pincer compensation)."""
    lines = _inc6_read(state_path).split("\n")
    marker = re.compile(r"^\s*Session (\d+) DISCOVERIES:")
    starts = [i for i, ln in enumerate(lines) if marker.match(ln)]
    moved = []
    for i in sorted(starts, reverse=True):
        sess = marker.match(lines[i]).group(1)
        other = re.compile(rf"^- \*\*S(?!{sess}\b)\d+:\*\*")
        end = len(lines)
        for j in range(i + 1, len(lines)):
            if (lines[j].startswith("## ") or marker.match(lines[j])
                    or other.match(lines[j])):
                end = j
                break
        moved.append("\n".join(lines[i:end]).rstrip("\n"))
        del lines[i:end]
    _inc6_write(state_path, "\n".join(lines))
    if moved:
        _inc6_write(archive_path,
                    _inc6_read(archive_path).rstrip("\n") + "\n\n"
                    + "\n\n".join(reversed(moved)) + "\n")


def _inc6_project(tmp_path, drain=False):
    """Copytree the live pentad into a throwaway git repo. With
    drain=True, additionally bring the tree to the rotation fixed
    point INCLUDING the entries that would age at S{N+1} (standalone
    executor run + hand-drain) so the transaction's clean path is
    reachable. Returns (proj, pentad, counter) as (str, str, int)."""
    proj = tmp_path / "proj"
    pentad = proj / "pentad"
    proj.mkdir()
    shutil.copytree(_INC6_REAL_PENTAD, pentad)
    # S29 TR hermeticity fix (w5-f14 family): the LIVE pentad
    # legitimately carries runtime transients between/after TRs
    # (.baseline.json from finalize; .tr-session.md between scaffold
    # and apply) — fixtures must start without them or the
    # created-files/author-once oracles false-fire on copied state.
    for _transient in ('.baseline.json', '.tr-session.md'):
        _tp = pentad / _transient
        if _tp.exists():
            _tp.unlink()
    proj_s, pentad_s = str(proj), str(pentad)
    n = governance_check._read_last_session(pentad_s)
    _inc6_git(proj_s, "init", "-q")
    _inc6_git(proj_s, "config", "user.name", "w5a")
    _inc6_git(proj_s, "config", "user.email", "w5a@fixture")
    _inc6_git(proj_s, "add", "-A")
    _inc6_git(proj_s, "commit", "-qm", f"fixture seed S{n} baseline")
    if drain:
        rot = governance_check.rotate_anti_bloat(pentad_s, apply=True)
        assert not any(line.startswith("FAIL") for line in rot), rot
        doc = governance_check._TR_DOC_PATHS
        arc = governance_check._TR_ARCHIVE_PATHS
        _inc6_drain_h3_entries(
            os.path.join(pentad_s, doc["history"]),
            os.path.join(pentad_s, arc["history"]), keep=0)
        _inc6_drain_h3_entries(
            os.path.join(pentad_s, doc["handoff"]),
            os.path.join(pentad_s, arc["handoff"]), keep=2)
        _inc6_drain_sll_blocks(
            os.path.join(pentad_s, doc["state"]),
            os.path.join(pentad_s, arc["state"]))
        _inc6_git(proj_s, "add", "-A")
        # NOTE: the subject must not carry the S{n+1} token — it
        # would be discovered as a session commit by the --grep=S
        # mechanism and feed sll-xref a fixture diff.
        _inc6_git(proj_s, "commit", "-qm",
                  "fixture pre-drain (aging)")
    return proj_s, pentad_s, n


def _inc6_seed_pads(proj, n, prior=True, current=True):
    """dev/ scratchpads: `current` (s{n+1}) is the in-flight pad the
    finalize deletes; `prior` (s{n}) makes the scratchpad-exists WARN
    signature part of the pre-apply baseline (session numbers
    normalize in _warn_signature, so the post-apply s{n+1} WARN is
    then INHERITED, not NEW)."""
    os.makedirs(os.path.join(proj, "dev"), exist_ok=True)
    if prior:
        _inc6_write(os.path.join(proj, "dev", f"scratchpad-s{n}.md"),
                    "prior pad\n")
    if current:
        _inc6_write(
            os.path.join(proj, "dev", f"scratchpad-s{n + 1}.md"),
            "in-flight pad\n")


def _inc6_section_body(text, anchor):
    lines = text.split("\n")
    s, e = governance_check._tr_locate_section(lines, anchor)
    return "\n".join(lines[s + 1:e]).strip("\n")


def _inc6_next_version(pentad):
    const = _inc6_read(os.path.join(
        pentad, governance_check._TR_DOC_PATHS["constitution"]))
    cur = governance_check._parse_version(
        governance_check._TR_FIELD_PARSE["gov_version"][1]
        .search(const).group(1))
    return f"{cur[0]}.{cur[1]}.{cur[2] + 1}"


def _inc6_deep_fences(pentad, session, recent_pad_lines=0):
    """A live-shape S{session} authoring deep enough to satisfy every
    post-apply retro check (tr-depth markers, debrief SD evidence,
    insights scan format, learning-log block, Active Work reference,
    export currency). Bodies derive from the fixture's own live
    sections so REPLACE ops carry realistic content."""
    state = _inc6_read(os.path.join(
        pentad, governance_check._TR_DOC_PATHS["state"]))
    newv = _inc6_next_version(pentad)
    cf = _inc6_section_body(state, "## Carry-Forward")
    cf = re.sub(r"^\| Last session \|.*$",
                f"| Last session | Session {session} "
                f"(2026-06-12 -> 2026-07-02) |", cf, count=1,
                flags=re.M)
    cf = re.sub(r"^\| Date\s+\|.*$", "| Date         | 2026-07-02 |",
                cf, count=1, flags=re.M)
    cf = re.sub(r"^\| Exported through \| S\d+",
                f"| Exported through | S{session}", cf, count=1,
                flags=re.M)
    aw = _inc6_section_body(state, "## Active Work")
    aw_row = (f"- S{session} (2026-07-02): W5 battery fixture close "
              f"— CARRY: none (Session {session})")
    aw = (
        aw.replace("\n\n---", f"\n{aw_row}\n\n---", 1)
        if "\n\n---" in aw else aw.rstrip("\n") + f"\n{aw_row}"
    )
    mx = _inc6_section_body(state, "## Metrics")
    gh = _inc6_section_body(state, "## Governance Health")
    # (W5-TFIX2) Bodies are LIVE-VERBATIM — the TESTS-A GH-label
    # rename workaround for the reported DIMENSION DISJOINTNESS
    # substring defect is REVERTED now that the fix slate judges
    # exact labels; the disjointness pin lives in
    # test_inc6_dimension_disjointness_exact_labels.
    pad = ""
    if recent_pad_lines:
        pad = "\n\n" + "\n".join(
            f"- fixture probe detail row {i} for the cap slice"
            for i in range(recent_pad_lines))
    return {
        "meta": (f"Session: {session}\nTitle: fixture close\n"
                 f"Date: 2026-07-02\nBump: Patch"),
        "state.carry_forward": cf,
        "state.active_work": aw,
        "state.metrics": mx,
        "state.governance_health": gh,
        # The trailing prior-session headline bullet terminates the
        # S{session} SLL slice (R6 rule) so sll-xref never charges
        # the section intro's file references to this session.
        "state.sll": (
            f"Session {session} DISCOVERIES:\n\n"
            f"- **S{session}:** fixture learning entry — governed "
            f"fixture close exercised end-to-end.\n"
            f"- **S{session - 1}:** prior-session headline retained "
            f"for quick scanning."),
        "handoff.sml_row": f"Session {session}: fixture harness run",
        "handoff.recent_session": (
            f"### Session {session} — 2026-07-02\n\n"
            f"**Focus:** fixture probe apply.\n\n"
            f"**Summary:** governed fixture close for the W5 test "
            f"battery.{pad}"),
        "history.entry": (
            f"### Session {session} — 2026-07-02\n\n"
            f"**Focus:** fixture governed close for the W5 "
            f"battery.\n\n"
            f"Governance Health snapshot:\n"
            f"| Metric | Value |\n"
            f"|---|---|\n"
            f"| Golden Rule violations | 0 |\n\n"
            f"State at end: Constitution v{newv}, primaries "
            f"current.\n\n"
            f"Decisions made:\n"
            f"  - fixture close decision recorded.\n"
            f"  - version bump ratified Patch.\n\n"
            f"Assumption Challenge: 2 verified, 0 implicit — "
            f"assumptions verified against the fixture corpus.\n"
            f"Scratchpad checkpoint count: 3 checkpoints "
            f"(scratchpad-s{session}.md).\n"
            f"Insights: no signals across 4 sources (SLL, GH, AF, "
            f"SI).\n\n"
            f"Session Debrief: SD-1 mechanical audit clean; SD-2 "
            f"clean; SD-3 no friction; SD-4 takeaway recorded.\n\n"
            f"Governance version: {newv}"),
        "memory.in_flight": "fixture in-flight nuance line.",
    }


def _inc6_write_bundle(pentad, fences):
    parts = [f"<!-- tr:{name} -->\n{body}\n<!-- /tr:{name} -->\n"
             for name, body in fences.items()]
    _inc6_write(os.path.join(pentad, ".tr-session.md"),
                "\n".join(parts))
    return os.path.join(pentad, ".tr-session.md")


_INC6_SENTINEL_BASELINE = (
    '{"schema": 1, "emitted": "S0 sentinel", "signatures": {}}\n')


def _inc6_seed_baseline(pentad):
    path = os.path.join(pentad, ".baseline.json")
    _inc6_write(path, _INC6_SENTINEL_BASELINE)
    return path


def _inc6_head(proj):
    return _inc6_git(proj, "rev-parse", "HEAD").stdout.strip()


# --- E1: gauntlet composition ----------------------------------------

def test_inc6_gauntlet_composition(tmp_path, monkeypatch):
    """INC6-E1: three disjoint layers, each check exactly once,
    crash-isolated; one consolidated-verdict JSON envelope."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)

    out = governance_check._run_tr_gauntlet(
        pentad, proj, in_transaction=True)
    env = json.loads(out)
    assert {"verdict", "details", "severity"} <= set(env)
    assert re.fullmatch(
        r"FAIL \(\d+ failures, \d+ warnings\)"
        r"|PASS \(\d+ warnings\)|PASS",
        env["verdict"]), env["verdict"]
    details = env["details"]
    # Layer evidence: (1) battery-owned tag, (2) Phase-C remainder
    # tag, (3) check_tr_execution final layer.
    assert any("[carry-forward]" in d or "[overhead-" in d
               for d in details), "layer-1 battery evidence missing"
    assert any(d.startswith("INFO [decision-dest]") for d in details)
    assert any("[tr-exec]" in d for d in details)
    # Exactly-once: singleton emissions appear exactly once across
    # the whole composition (a re-run check would double them).
    assert sum(1 for d in details
               if d.startswith("INFO [decision-dest]")) == 1
    assert sum(
        1 for d in details
        if d.startswith("INFO [tr-exec]: memory.md checks deferred")
    ) == 1
    # check_propagation is layer-1-owned (battery); layer 2 must not
    # re-run it: its INFO lines carry no duplicates.
    prop = [d for d in details
            if d.startswith("INFO [propagation]:")]
    assert prop and len(prop) == len(set(prop)), prop

    # Crash isolation: a layer-2 check raising must become one
    # 'FAIL [L5]: check crashed' line; the envelope still parses and
    # the final layer still runs.
    def _boom(pentad_dir):
        raise RuntimeError("inc6 fixture crash")
    monkeypatch.setattr(governance_check, "check_temporal", _boom)
    env2 = json.loads(governance_check._run_tr_gauntlet(
        pentad, proj, in_transaction=True))
    crash = [d for d in env2["details"]
             if d.startswith("FAIL [L5]: check crashed")]
    assert len(crash) == 1 and "RuntimeError" in crash[0], crash
    assert any("[tr-exec]" in d for d in env2["details"])
    assert env2["verdict"].startswith("FAIL")
    flat = (env2["severity"]["high"] + env2["severity"]["med"]
            + env2["severity"]["low"])
    assert crash[0] in flat


# --- E2: bundle validation stage -------------------------------------

def test_inc6_bundle_monotonic_rejects(tmp_path, monkeypatch):
    """INC6-E2 MONOTONIC-FORWARD: '==' / '<' / '>' each hard-fail
    with their DISTINCT diagnostic; '+1' proceeds; the '==' shape
    hard-stops the transaction before any write."""
    _inc6_env(monkeypatch)
    pentad_p = tmp_path / "pentad"
    shutil.copytree(_INC6_REAL_PENTAD, pentad_p)
    # S29 TR hermeticity fix (w5-f14 family): prune the live tree's
    # runtime transients from the copy — the no-.baseline.json
    # oracle below must judge THIS transaction, not copied state.
    for _transient in ('.baseline.json', '.tr-session.md'):
        _tp = pentad_p / _transient
        if _tp.exists():
            _tp.unlink()
    pentad = str(pentad_p)
    n = governance_check._read_last_session(pentad)
    fences = _inc6_deep_fences(pentad, n + 1)

    def _validate(session):
        f = dict(fences)
        f["meta"] = (f"Session: {session}\nTitle: fixture close\n"
                     f"Date: 2026-07-02\nBump: Patch")
        path = _inc6_write_bundle(pentad, f)
        bundle = governance_check._parse_tr_bundle(path)
        return governance_check._validate_tr_bundle(bundle, pentad)

    res_eq = _validate(n)
    assert any(r.startswith("FAIL") and "PRE-BUMPED" in r
               for r in res_eq), res_eq
    res_lt = _validate(n - 1)
    assert any(r.startswith("FAIL") and "STALE DUPLICATE" in r
               for r in res_lt), res_lt
    res_gt = _validate(n + 2)
    assert any(r.startswith("FAIL") and "MISSED PRIOR TR" in r
               for r in res_gt), res_gt
    res_ok = _validate(n + 1)
    assert not any("MONOTONIC-FORWARD" in r and r.startswith("FAIL")
                   for r in res_ok), res_ok

    # Transaction grain: the '==' bundle hard-stops at step 1 —
    # zero writes, no baseline bootstrap, no rollback machinery.
    f = dict(fences)
    f["meta"] = (f"Session: {n}\nTitle: fixture close\n"
                 f"Date: 2026-07-02\nBump: Patch")
    _inc6_write_bundle(pentad, f)
    before = _inc6_tree_bytes(pentad)
    txn = governance_check._tr_apply_transaction(
        pentad, str(tmp_path), dry_run=False)
    assert not txn["clean"] and not txn["rolled_back"]
    assert any("hard stop before any write" in r
               for r in txn["results"]), txn["results"]
    assert _inc6_tree_bytes(pentad) == before
    assert not os.path.isfile(
        os.path.join(pentad, ".baseline.json"))


def test_inc6_bundle_counter_advance_required(tmp_path, monkeypatch):
    """INC6-E2 COUNTER-ADVANCE: the carry_forward fence must ITSELF
    carry the advanced counter row (B5: the live-doc advance belongs
    to the splice alone)."""
    _inc6_env(monkeypatch)
    pentad_p = tmp_path / "pentad"
    shutil.copytree(_INC6_REAL_PENTAD, pentad_p)
    pentad = str(pentad_p)
    n = governance_check._read_last_session(pentad)
    fences = _inc6_deep_fences(pentad, n + 1)

    def _validate(cf_body):
        f = dict(fences)
        f["state.carry_forward"] = cf_body
        path = _inc6_write_bundle(pentad, f)
        bundle = governance_check._parse_tr_bundle(path)
        return governance_check._validate_tr_bundle(bundle, pentad)

    # (a) row absent entirely -> hard-fail.
    no_row = re.sub(r"^\| Last session \|.*$\n?", "",
                    fences["state.carry_forward"], flags=re.M)
    res = _validate(no_row)
    assert any(r.startswith("FAIL") and "COUNTER-ADVANCE" in r
               and "no 'Last session' row" in r for r in res), res
    # (b) row present but NOT advanced -> hard-fail naming the
    # expected value.
    stale = fences["state.carry_forward"].replace(
        f"Session {n + 1}", f"Session {n}", 1)
    res = _validate(stale)
    assert any(r.startswith("FAIL") and "COUNTER-ADVANCE" in r
               and f"S{n + 1}" in r for r in res), res
    # (c) advanced row -> no COUNTER-ADVANCE fail.
    res = _validate(fences["state.carry_forward"])
    assert not any("COUNTER-ADVANCE" in r and r.startswith("FAIL")
                   for r in res), res


def test_inc6_bundle_depth_gate(tmp_path, monkeypatch):
    """INC6-E2 DEPTH GATE: a shallow/prose history.entry hard-fails
    (GH-snapshot arm AND assumption arm, distinct lines); the
    checkpoint count satisfies the evidence WARN; depth is judged by
    structure, never size (a tiny REPLACE-type metrics body is not
    failed — Disposition 2)."""
    _inc6_env(monkeypatch)
    pentad_p = tmp_path / "pentad"
    shutil.copytree(_INC6_REAL_PENTAD, pentad_p)
    pentad = str(pentad_p)
    n = governance_check._read_last_session(pentad)
    fences = _inc6_deep_fences(pentad, n + 1)

    def _validate(f):
        path = _inc6_write_bundle(pentad, f)
        bundle = governance_check._parse_tr_bundle(path)
        return governance_check._validate_tr_bundle(bundle, pentad)

    shallow = dict(fences)
    shallow["history.entry"] = (
        f"### Session {n + 1} — 2026-07-02\n\n"
        f"Prose-only recap of the session without any structure.")
    res = _validate(shallow)
    depth_fails = [r for r in res
                   if r.startswith("FAIL") and "DEPTH GATE" in r]
    assert len(depth_fails) == 2, res
    assert any("Governance Health" in r for r in depth_fails)
    assert any("assumption" in r.lower() for r in depth_fails)
    assert any(r.startswith("WARN") and "checkpoint" in r
               for r in res), res

    # Deep entry (GH snapshot + assumption + checkpoint): no depth
    # fail, no checkpoint WARN.
    res = _validate(fences)
    assert not any("DEPTH GATE" in r for r in res), res
    assert not any(r.startswith("WARN") and "checkpoint" in r
                   for r in res), res

    # No size floor on REPLACE-type sections: a tiny metrics body
    # must not produce any FAIL of its own.
    tiny = dict(fences)
    tiny["state.metrics"] = (
        "| Metric | Value | Source |\n|---|---|---|\n"
        "| Test status | fixture green | [source: fixture] |")
    res = _validate(tiny)
    assert not any(r.startswith("FAIL") and "state.metrics" in r
                   for r in res), res


# --- E3: splice builder + version bump -------------------------------

def test_inc6_splice_anchor_agreement(tmp_path, monkeypatch):
    """INC6-E3: against a fixture carrying the live heading surface,
    every bound fence op lands at its table anchor — in memory only
    (B5: the builder writes nothing)."""
    _inc6_env(monkeypatch)
    pentad_p = tmp_path / "pentad"
    shutil.copytree(_INC6_REAL_PENTAD, pentad_p)
    pentad = str(pentad_p)
    n = governance_check._read_last_session(pentad)
    fences = _inc6_deep_fences(pentad, n + 1)
    path = _inc6_write_bundle(pentad, fences)
    bundle = governance_check._parse_tr_bundle(path)
    disk_before = _inc6_tree_bytes(pentad)

    docs, results = governance_check._build_spliced_docs(
        bundle, pentad)

    assert not any(r.startswith("FAIL") for r in results), results
    # One PASS [tr-splice] per bound splicing fence, naming it.
    for name in ("state.carry_forward", "state.active_work",
                 "state.metrics", "state.governance_health",
                 "state.sll", "handoff.sml_row",
                 "handoff.recent_session", "history.entry"):
        assert any(r.startswith("PASS [tr-splice]")
                   and f"'{name}'" in r
                   for r in results), (name, results)
    # In-memory only: the disk is byte-identical.
    assert _inc6_tree_bytes(pentad) == disk_before

    doc = governance_check._TR_DOC_PATHS
    new_state = docs[doc["state"]]
    new_handoff = docs[doc["handoff"]]
    new_history = docs[doc["history"]]
    # Carry-Forward REPLACE carried the advanced counter row.
    assert re.search(
        rf"^\| Last session \| Session {n + 1} ", new_state, re.M)
    # SLL PREPEND landed inside its own section.
    lines = new_state.split("\n")
    s, e = governance_check._tr_locate_section(
        lines, "## Session Learning Log")
    assert any(f"Session {n + 1} DISCOVERIES:" in ln
               for ln in lines[s:e])
    # History PREPEND: the new entry is the FIRST session entry
    # (newest-first, before the prior newest marker).
    first_entry = re.search(r"^### Session (\d+)\b", new_history,
                            re.M)
    assert first_entry and int(first_entry.group(1)) == n + 1
    # Recent Sessions PREPEND: S{n+1} before S{n}.
    i_new = new_handoff.find(f"### Session {n + 1} ")
    i_old = new_handoff.find(f"### Session {n} ")
    assert i_new >= 0 and (i_old == -1 or i_new < i_old)
    # SML APPEND: the new row sits after the prior session's row.
    i_row = new_handoff.find(
        f"Session {n + 1}: fixture harness run")
    i_prior_row = new_handoff.find(f"Session {n}:")
    assert i_row > i_prior_row >= 0
    # meta REWRITE stamped the unique 'Last update:' line.
    assert "Last update: 2026-07-02" in docs[doc["constitution"]]


def _inc6_mini_pentad(base, version_lines):
    """Synthetic minimal pentad for the version-bump pin: every table
    section present, counter row, and ONE or TWO literal
    '^Governance version:' lines in the Constitution."""
    pentad = base / "pentad"
    for family in governance_check._TR_FAMILIES:
        sections = governance_check._TR_SECTION_ANCHORS[
            family]["sections"]
        parts = [f"# {family.upper()}\n"]
        for section in sections:
            if section == "## Carry-Forward":
                parts.append(
                    "## Carry-Forward\n\n| Field | Value |\n"
                    "|---|---|\n"
                    "| Last session | Session 7 (2026-07-01) |\n\n")
            elif section == "## Identity":
                parts.append(
                    "## Identity\n\nGovernance version: 1.2.3\n\n")
            elif section == "## Governance Tracking":
                body = "## Governance Tracking\n\n"
                if version_lines == 2:
                    body += ("Governance version: 1.2.3\n"
                             "Last update: 2026-01-01\n")
                body += "\n"
                parts.append(body)
            elif section == "## Session Archive":
                parts.append(
                    "## Session Archive\n\n"
                    "### Session 7 — 2026-07-01\n\nseed entry.\n\n")
            else:
                parts.append(f"{section}\n\n(none)\n\n")
        _write(pentad / governance_check._TR_DOC_PATHS[family],
               "\n".join(parts))
    return str(pentad)


def test_inc6_version_bump_propagation(tmp_path, monkeypatch):
    """INC6-E3 version bump: EVERY '^Governance version:' occurrence
    updated (ONE- and TWO-line fixtures — the C13 both-resolutions
    pin) and the new History entry's version line stamped
    mechanically (the author's number never survives)."""
    _inc6_env(monkeypatch)
    for k in (1, 2):
        base = tmp_path / f"v{k}"
        base.mkdir()
        pentad = _inc6_mini_pentad(base, version_lines=k)
        fences = {
            "meta": ("Session: 8\nTitle: mini close\n"
                     "Date: 2026-07-02\nBump: Patch"),
            "history.entry": (
                "### Session 8 — 2026-07-02\n\n"
                "Governance Health snapshot present.\n"
                "Assumption noted.\ncheckpoint count: 1.\n"
                "Governance version: 0.9.9"),
        }
        path = _inc6_write_bundle(pentad, fences)
        bundle = governance_check._parse_tr_bundle(path)
        docs, results = governance_check._build_spliced_docs(
            bundle, pentad)
        assert not any(r.startswith("FAIL") for r in results), (
            k, results)
        assert any(r.startswith("PASS [tr-version]")
                   and "1.2.3 -> 1.2.4" in r for r in results), (
            k, results)
        doc = governance_check._TR_DOC_PATHS
        got = re.findall(r"(?m)^Governance version: (.*)$",
                         docs[doc["constitution"]])
        assert got == ["1.2.4"] * k, (k, got)
        assert any(f"{k} '^Governance version:' occurrence" in r
                   for r in results), (k, results)
        # History stamp: the author's 0.9.9 is REWRITTEN to the new
        # version inside the new S8 entry.
        hist = docs[doc["history"]]
        assert "0.9.9" not in hist
        i8 = hist.find("### Session 8 ")
        i7 = hist.find("### Session 7 ")
        i_stamp = hist.find("Governance version: 1.2.4")
        assert 0 <= i8 < i_stamp < i7, (i8, i_stamp, i7)


# --- E4: transaction core (rollback predicate, caps, dry-run) --------

def test_inc6_rollback_on_fail(tmp_path, monkeypatch):
    """INC6-E4 step 8, arm (a): a bundle inducing a post-apply
    gauntlet FAIL rolls back FULLY — docs byte-identical, no commit,
    old baseline restored, bundle PRESERVED (the historical
    'docs half-patched vs committed' shape cannot persist)."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n)
    fences = _inc6_deep_fences(pentad, n + 1)
    # Induced fault: the history entry's header names a session that
    # is NOT the one being closed -> post-apply check_tr_execution
    # finds no History entry for S{n+1} (a FAIL) while the step-1
    # depth gate still passes.
    fences["history.entry"] = fences["history.entry"].replace(
        f"### Session {n + 1} ", f"### Session {n + 99} ", 1)
    _inc6_write_bundle(pentad, fences)
    _inc6_seed_baseline(pentad)
    before = _inc6_tree_bytes(pentad)
    head = _inc6_head(proj)

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)

    assert txn["rolled_back"] and not txn["clean"]
    # Right-reason pin: the induced FAIL is among the triggers.
    assert any(
        r.startswith("ROLLBACK-TRIGGER [tr-apply]: FAIL")
        and f"no History entry for Session {n + 1}" in r
        for r in txn["results"]), txn["results"]
    # Restore totality: every pentad byte identical — docs restored,
    # bundle PRESERVED, sentinel baseline restored, created files
    # unlinked.
    assert _inc6_tree_bytes(pentad) == before
    assert _inc6_read(os.path.join(pentad, ".baseline.json")) \
        == _INC6_SENTINEL_BASELINE
    assert os.path.isfile(os.path.join(pentad, ".tr-session.md"))
    # NO commit.
    assert _inc6_head(proj) == head
    assert any("safely re-runnable" in r for r in txn["results"])


def test_inc6_rollback_on_new_noncap_warn(tmp_path, monkeypatch):
    """INC6-E4 step 8, arm (b) ALONE: zero FAILs, but a WARN that is
    NEW versus pentad/.baseline.json (non-exempt class) triggers the
    full rollback. Lever (W5 fix-slate retarget — the original
    scratchpad lever is retired by the in-transaction deferral): the
    SPLICE ITSELF introduces the WARN — the fixture's pre-apply
    Carry-Forward 'Next action' is verb-first (clean baseline), the
    bundle's spliced row is non-verb-first, so the post-apply
    [carry-forward] WARN has no baselined signature."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n, prior=True, current=True)
    state_p = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["state"])
    st = _inc6_read(state_p)
    st = re.sub(r"^\| Next action  \|.*$",
                "| Next action  | Run the next wave per the manifest. |",
                st, count=1, flags=re.M)
    with open(state_p, "w") as f:
        f.write(st)
    _inc6_git(proj, "add", "-A")
    _inc6_git(proj, "commit", "-q", "-m",
              "fixture: verb-first baseline CF")
    fences = _inc6_deep_fences(pentad, n + 1)
    fences["state.carry_forward"] = re.sub(
        r"^\| Next action  \|.*$",
        "| Next action  | Deliverable hardening pass over the caps. |",
        fences["state.carry_forward"], count=1, flags=re.M)
    _inc6_write_bundle(pentad, fences)
    before = _inc6_tree_bytes(pentad)
    head = _inc6_head(proj)

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)

    assert txn["rolled_back"] and not txn["clean"]
    triggers = [r for r in txn["results"]
                if r.startswith("ROLLBACK-TRIGGER")]
    # Pure WARN-arm rollback: no FAIL trigger at all.
    assert triggers and not any(
        r.startswith("ROLLBACK-TRIGGER [tr-apply]: FAIL")
        for r in triggers), triggers
    assert all("NEW non-exempt WARN vs baseline" in r
               for r in triggers), triggers
    assert any("carry-forward" in r for r in triggers), triggers
    assert _inc6_tree_bytes(pentad) == before
    assert _inc6_head(proj) == head


def test_inc6_inherited_warn_does_not_block(tmp_path, monkeypatch):
    """INC6-E4 step 8: a WARN whose normalized signature is in the
    pre-apply baseline (INHERITED) never triggers rollback — the
    apply stands with the WARN still present post-apply. Lever
    (W5-TFIX2 retarget): the battery's 'memory.md still exists'
    WARN, present on both sides of the apply. The original
    scratchpad lever is retired by the fix slate — the
    in-transaction gauntlet now DEFERS the scratchpad checks (see
    test_inc6_gauntlet_in_transaction_scratchpad_deferral)."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n)
    # The inheritable lever: a pre-existing (stale) briefing file.
    # The battery WARNs on its existence in the step-6 baseline
    # run and the step-8 run alike; the apply never touches it
    # (only the finalize window does, and it is not called here).
    _inc6_write(os.path.join(proj, "memory.md"),
                "OLD BRIEFING SENTINEL\n")
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)

    assert txn["clean"] and not txn["rolled_back"], txn["results"]
    assert not any(r.startswith("ROLLBACK-TRIGGER")
                   for r in txn["results"])
    mem_warns = [d for d in txn["post_gauntlet"]["details"]
                 if d.startswith("WARN")
                 and "memory.md still exists" in d]
    assert mem_warns, txn["post_gauntlet"]["details"]
    # Non-exempt class: only INHERITANCE (never the cap
    # exemption) can have let this WARN through.
    tag = re.match(r"^WARN \[([^\]]+)\]", mem_warns[0]).group(1)
    assert tag not in governance_check._ROLLBACK_EXEMPT_WARN_CLASSES
    # The surviving WARN really is inherited: its signature is in
    # the emitted pre-apply baseline.
    with open(os.path.join(pentad, ".baseline.json"),
              encoding="utf-8") as f:
        baseline_sigs = json.load(f)["signatures"]
    assert governance_check._warn_signature(mem_warns[0]) \
        in baseline_sigs


def test_inc6_cap_warn_rollback_exempt(tmp_path, monkeypatch):
    """INC6-E4 step 8 exemption (B3, WARN-scoped only): an over-cap
    entry yields the cap-class WARN — NEW versus the baseline — and
    the apply PROCEEDS (the sole exempt class; the INC5 slot is
    WIRED and runs live in this fixture)."""
    if getattr(governance_check, "check_tr_entry_caps", None) is None:
        pytest.skip("INC5 cap slot unwired — exemption untestable")
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n)
    # 60 extra Recent-Sessions lines: the handoff D-3 union crosses
    # its per-session cap while total overhead stays under the 20%
    # ceiling (no co-tripped overhead WARN shape change).
    _inc6_write_bundle(
        pentad,
        _inc6_deep_fences(pentad, n + 1, recent_pad_lines=60))

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)

    assert txn["clean"] and not txn["rolled_back"], txn["results"]
    assert not any(r.startswith("ROLLBACK-TRIGGER")
                   for r in txn["results"])
    # The step-5 cap gate saw the over-cap and ACCEPTED it.
    assert any("over-cap WARN(s) ACCEPTED" in r
               for r in txn["results"]), txn["results"]
    # The post-apply gauntlet carries the live cap WARN...
    cap_warns = [d for d in txn["post_gauntlet"]["details"]
                 if d.startswith("WARN [tr-entry-caps]")]
    assert cap_warns, txn["post_gauntlet"]["details"]
    # ...and it is genuinely NEW versus the pre-apply baseline (the
    # exemption, not inheritance, is what let it through).
    with open(os.path.join(pentad, ".baseline.json"),
              encoding="utf-8") as f:
        baseline_sigs = json.load(f)["signatures"]
    assert governance_check._warn_signature(cap_warns[0]) \
        not in baseline_sigs
    # Step-9 cap-usage report present.
    assert any(r.startswith("INFO [tr-caps]: usage")
               for r in txn["results"]), txn["results"]


def test_inc6_dry_run_zero_live_writes(tmp_path, monkeypatch):
    """INC6-E4 step 9 / --dry-run: the FULL sequence runs against a
    temp copytree; the live tree is byte-identical afterwards (hash
    over every file); the diffstat is reported; the bundle is not
    consumed."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)
    _inc6_seed_pads(proj, n)
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))
    before = _inc6_tree_bytes(proj)
    head = _inc6_head(proj)

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=True)

    assert txn["dry_run"]
    assert txn["operative_pentad"] != pentad
    assert any("--dry-run" in r for r in txn["results"])
    assert any(r.startswith("DIFFSTAT [tr-apply]")
               for r in txn["results"])
    # Zero live-tree writes: every byte identical, no baseline
    # materialized live, bundle still present, HEAD unchanged.
    assert _inc6_tree_bytes(proj) == before
    assert not os.path.isfile(
        os.path.join(pentad, ".baseline.json"))
    assert os.path.isfile(os.path.join(pentad, ".tr-session.md"))
    assert _inc6_head(proj) == head


# --- E5: atomic finalize ----------------------------------------------

def test_inc6_finalize_order(tmp_path, monkeypatch):
    """INC6-E5 success path: final baseline from the SAME step-8
    results object (call-count spy: the gauntlet is never re-run);
    memory.md assembled + gated IN the finalize window (before the
    bundle pre-delete, before the commit); bundle absent from the
    commit's tree; memory.md unstaged; scratchpad deleted; subject
    'tr(S{N}): <title>' with no authorship trailer."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n)
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))

    calls = {"n": 0}
    real_gauntlet = governance_check._run_tr_gauntlet

    def spy(*args, **kwargs):
        calls["n"] += 1
        return real_gauntlet(*args, **kwargs)

    monkeypatch.setattr(governance_check, "_run_tr_gauntlet", spy)

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)
    assert txn["clean"], txn["results"]
    assert calls["n"] == 2  # step 6 + step 8

    fin = governance_check._tr_finalize(txn, pentad, proj)
    assert txn["finalized"], fin
    # SAME-RUN baseline: no third gauntlet invocation...
    assert calls["n"] == 2
    # ...and the written baseline is exactly the step-8 object's
    # WARN signature set.
    with open(os.path.join(pentad, ".baseline.json"),
              encoding="utf-8") as f:
        baseline_sigs = set(json.load(f)["signatures"])
    post_sigs = {governance_check._warn_signature(d)
                 for d in txn["post_gauntlet"]["details"]
                 if d.startswith("WARN")}
    assert baseline_sigs == post_sigs

    # Memory assembled + gated IN-WINDOW, strictly before the bundle
    # pre-delete, strictly before the commit.
    i_gate = next(i for i, r in enumerate(fin)
                  if r == "PASS [memory-briefing]")
    i_mem = next(i for i, r in enumerate(fin)
                 if "assembled + gated IN-WINDOW" in r)
    i_del = next(i for i, r in enumerate(fin)
                 if "bundle pre-deleted STRICTLY" in r)
    i_commit = next(i for i, r in enumerate(fin)
                    if r.startswith("PASS [tr-commit]: committed"))
    assert i_gate < i_del < i_commit and i_mem < i_del
    memory = _inc6_read(os.path.join(proj, "memory.md"))
    assert memory.startswith(f"# S{n + 2} Boot Briefing")
    assert "fixture in-flight nuance line." in memory

    # Bundle: pre-deleted from disk AND absent from the commit tree
    # while the spliced docs ARE committed.
    assert not os.path.isfile(
        os.path.join(pentad, ".tr-session.md"))
    tree = _inc6_git(proj, "ls-tree", "-r", "--name-only",
                     "HEAD").stdout.splitlines()
    assert "pentad/.tr-session.md" not in tree
    assert ("pentad/"
            + governance_check._TR_DOC_PATHS["state"]) in tree
    # memory.md: never staged, never committed.
    assert _inc6_git(proj, "ls-files", "--",
                     "memory.md").stdout.strip() == ""
    assert "memory.md" not in tree
    # Scratchpad deleted at the GST-14 derivation (counter = n+1
    # after the splice).
    assert not os.path.isfile(
        os.path.join(proj, "dev", f"scratchpad-s{n + 1}.md"))
    # Commit subject grammar + no authorship trailers (##RULES##).
    subject = _inc6_git(proj, "log", "-1",
                        "--format=%s").stdout.strip()
    assert subject == f"tr(S{n + 1}): fixture close"
    body = _inc6_git(proj, "log", "-1", "--format=%B").stdout
    assert "Co-Authored-By" not in body


def test_inc6_commit_failure_symmetric_restore(tmp_path, monkeypatch):
    """INC6-E5 clause 5: a commit failure restores {bundle, docs, old
    baseline} symmetrically — no third state, HEAD unchanged, index
    clean, the finalize-written memory.md removed."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n)
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))
    _inc6_seed_baseline(pentad)
    # Deterministic commit failure: a repo-local pre-commit hook.
    hook = os.path.join(proj, ".git", "hooks", "pre-commit")
    _inc6_write(hook, "#!/bin/sh\nexit 1\n")
    os.chmod(hook, 0o755)
    before = _inc6_tree_bytes(pentad)
    head = _inc6_head(proj)

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)
    assert txn["clean"], txn["results"]
    fin = governance_check._tr_finalize(txn, pentad, proj)

    assert not txn["finalized"]
    assert txn["rolled_back"] and not txn["clean"]
    assert any(r.startswith("FAIL [tr-commit]: git commit failed")
               for r in fin), fin
    assert any("symmetric" in r for r in fin), fin
    # {bundle, docs, old baseline} — all bytes restored.
    assert _inc6_tree_bytes(pentad) == before
    assert _inc6_read(os.path.join(pentad, ".baseline.json")) \
        == _INC6_SENTINEL_BASELINE
    assert os.path.isfile(os.path.join(pentad, ".tr-session.md"))
    # The finalize-written memory.md does not survive the failure.
    assert not os.path.isfile(os.path.join(proj, "memory.md"))
    # No commit, nothing left staged.
    assert _inc6_head(proj) == head
    assert _inc6_git(proj, "diff", "--cached",
                     "--name-only").stdout.strip() == ""


def test_inc6_memory_gate_fail_aborts(tmp_path, monkeypatch):
    """INC6-E5 clause 2: a briefing-gate FAIL aborts the ENTIRE apply
    with symmetric restore — the bundle is never deleted (the gate
    precedes the pre-delete), the set-aside pre-existing memory.md
    comes back byte-identical, docs and old baseline restored, no
    commit."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n)
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))
    _inc6_seed_baseline(pentad)
    _inc6_write(os.path.join(proj, "memory.md"),
                "OLD BRIEFING SENTINEL\n")
    before_pentad = _inc6_tree_bytes(pentad)
    head = _inc6_head(proj)

    # Fault injection at the producer seam: a stale-header briefing
    # makes the SHARED freshness predicate (check_memory_briefing)
    # FAIL inside the finalize window.
    monkeypatch.setattr(
        governance_check, "_assemble_memory_md",
        lambda pentad_dir, future_intent=None, in_flight_nuance=None:
        "# S1 Boot Briefing\n\nstale fixture briefing\n")

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)
    assert txn["clean"], txn["results"]
    fin = governance_check._tr_finalize(txn, pentad, proj)

    assert not txn["finalized"]
    assert txn["rolled_back"] and not txn["clean"]
    assert any(r.startswith("FAIL [memory-briefing]")
               for r in fin), fin
    assert any("memory briefing gate FAIL" in r for r in fin), fin
    # Symmetric restore: docs + bundle + old baseline + the
    # set-aside memory.md; no commit.
    assert _inc6_tree_bytes(pentad) == before_pentad
    assert os.path.isfile(os.path.join(pentad, ".tr-session.md"))
    assert _inc6_read(os.path.join(pentad, ".baseline.json")) \
        == _INC6_SENTINEL_BASELINE
    assert _inc6_read(os.path.join(proj, "memory.md")) \
        == "OLD BRIEFING SENTINEL\n"
    assert _inc6_head(proj) == head


# --- W5 barrier-fix pin -----------------------------------------------

def test_inc6_gauntlet_in_transaction_memory_deferral(
        tmp_path, monkeypatch):
    """W5 barrier fix (slot A, a8d4203): inside the transaction
    window (in_transaction=True) the Phase-D.4 memory checks DEFER
    with one INFO line on a memory-less root — no memory FAILs, and
    the envelope PASSes absent other faults. The DEFAULT path stays
    byte-identical to the pre-fix behavior: BOTH memory FAILs emit.
    The exact set-difference between the two runs is pinned."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)
    assert not os.path.isfile(os.path.join(proj, "memory.md"))

    env_txn = json.loads(governance_check._run_tr_gauntlet(
        pentad, proj, in_transaction=True))
    env_def = json.loads(governance_check._run_tr_gauntlet(
        pentad, proj))

    deferral = [d for d in env_txn["details"]
                if d.startswith(
                    "INFO [tr-exec]: memory.md checks deferred")]
    assert len(deferral) == 1, env_txn["details"]
    assert not any(
        d.startswith("FAIL [tr-exec]: memory.md not found")
        for d in env_txn["details"])
    assert not any(d.startswith("FAIL [memory-briefing]")
                   for d in env_txn["details"])
    assert env_txn["verdict"].startswith("PASS"), env_txn["verdict"]

    fail_notfound = [d for d in env_def["details"]
                     if d.startswith(
                         "FAIL [tr-exec]: memory.md not found")]
    fail_briefing = [d for d in env_def["details"]
                     if d.startswith("FAIL [memory-briefing]")]
    assert len(fail_notfound) == 1 and len(fail_briefing) == 1, \
        env_def["details"]
    assert env_def["verdict"].startswith("FAIL"), env_def["verdict"]

    # Byte-identical default path, MEMORY axis (W5-TFIX2 rescope:
    # the fix slate adds a parallel scratchpad deferral on the same
    # flag, owned by the tfix2 scratchpad pin — this pin is
    # axis-scoped): the memory-side divergence between the two runs
    # is EXACTLY {INFO deferral} vs {the two memory FAIL lines},
    # and NOTHING outside the two deferral families diverges.
    txn_set = set(env_txn["details"])
    def_set = set(env_def["details"])
    assert {d for d in txn_set - def_set if "memory" in d} \
        == set(deferral)
    assert {d for d in def_set - txn_set if "memory" in d} \
        == {fail_notfound[0], fail_briefing[0]}
    leak = [d for d in (txn_set ^ def_set)
            if "memory" not in d and "scratchpad" not in d]
    assert not leak, leak


# =====================================================================
# --- L-32 INC6-E17 (W5-TESTS-B): the MODES/RIDERS battery ------------
# Covers E6 (emit-context), E7 (scaffold), E8 (prelude), E9 (CLI),
# E10 (close/strike scope), E11 (advisory exit codes), E12
# (check-scratchpad standalone), E13 (wrapper), E14 (gitignore),
# boundary B5 (Step-Zero never writes State), E18 (debrief routing
# wording). Fixtures are tmp_path copytree pentads inside throwaway
# git repos (GIT_CONFIG_GLOBAL=/dev/null); the live tree is only
# READ (copy sources, `bash -n`, `git check-ignore`) — never
# written. Expected outcomes derive from INC6.md (§1 blocks E6-E14 +
# E18, §4 boundaries), never from observed code behavior.
# =====================================================================

_INC6B_GC = os.path.join(_INC2_PROJECT_ROOT, "governance_check.py")
_INC6B_WRAPPER = os.path.join(_INC2_PROJECT_ROOT, "Truth-Ritual.sh")

# The seven design-enumerated --emit-context fields (INC6-E6 'What',
# items 1-7 — the design's enumeration, not the donor's eight-field
# variant).
_INC6B_SEVEN_FIELDS = {
    "session_counter", "governance_version", "commits_since_tr",
    "ledger_reconciliation_advisory", "bump_recommendation",
    "cap_utilization", "splice_anchors",
}


def _inc6b_env():
    """Hermetic subprocess env (fixture-git + no ambient Veritas)."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null",
               PYTHONDONTWRITEBYTECODE="1")
    env.pop("VERITAS_SOURCE_DIR", None)
    return env


def _inc6b_tree_bytes(root):
    """Byte snapshot of EVERY file under root except .git — unlike
    _inc6_tree_bytes this one includes .tmp, so a sneaky write to
    the 'ephemeral' area still trips the read-only oracles."""
    snap = {}
    for r, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        for fn in files:
            p = os.path.join(r, fn)
            with open(p, "rb") as f:
                snap[os.path.relpath(p, root)] = f.read()
    return snap


def _inc6b_pad(n):
    """A canonical-format scratchpad (the E12 skeleton shape) that
    must validate with zero FAILs."""
    return (
        "--- SCRATCHPAD BOUNDARY: DO NOT COMPRESS ---\n\n"
        f"## Checkpoint 1 — S{n}, 2026-07-02\n\n"
        "### Priorities\n(none)\n\n"
        "### Working Notes\nfixture notes\n\n"
        "### Landmarks\nfixture landmark\n\n"
        "--- END CHECKPOINT 1 ---\n"
    )


def _inc6b_cli_project(tmp_path, wrapper=False):
    """_inc6_project plus a COPY of governance_check.py (and
    optionally Truth-Ritual.sh) inside the fixture, so CLI runs
    exercise pentad/root RESOLUTION against the fixture tree — the
    copied script's _find_pentad sees the fixture pentad as its own
    sibling; the real tree is never the resolution target."""
    proj, pentad, n = _inc6_project(tmp_path)
    shutil.copy(_INC6B_GC, os.path.join(proj, "governance_check.py"))
    shutil.copytree(
        os.path.join(_INC2_PROJECT_ROOT, "govcheck"),
        os.path.join(proj, "govcheck"),
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    if wrapper:
        dst = os.path.join(proj, "Truth-Ritual.sh")
        shutil.copy(_INC6B_WRAPPER, dst)
        os.chmod(dst, 0o755)
    return proj, pentad, n


def _inc6b_run(proj, *args, cwd=None):
    """Run the fixture-copied governance_check.py by subprocess."""
    return subprocess.run(
        [sys.executable, "governance_check.py", *args],
        cwd=cwd or proj, capture_output=True, text=True,
        env=_inc6b_env(),
    )


def _inc6b_run_real(*args, cwd):
    """Run the REAL governance_check.py against explicit fixture
    paths (read-only toward the real tree: every path argument is a
    fixture path)."""
    return subprocess.run(
        [sys.executable, _INC6B_GC, *args],
        cwd=cwd, capture_output=True, text=True, env=_inc6b_env(),
    )


_INC6B_FENCE_RE = re.compile(
    r"<!-- tr:([A-Za-z0-9_.]+) -->\n(.*?)<!-- /tr:\1 -->", re.S)


def _inc6b_fences(text):
    """Independent parse of the E2 fence grammar (spec: DIST §3.3
    '<!-- tr:NAME -->') — deliberately NOT _parse_tr_bundle, so the
    scaffold oracle does not depend on the parser under test.
    Returns (list[(name, body)], outside_text)."""
    pairs = [(m.group(1), m.group(2))
             for m in _INC6B_FENCE_RE.finditer(text)]
    outside = _INC6B_FENCE_RE.sub("", text)
    return pairs, outside


def _inc6b_seed_ledger(proj, rows):
    """Fixture work ledger at {proj}/.methodology/work-ledger.md;
    rows = [(id, status)] in the live '- id:' block grammar."""
    body = "# Work Ledger\n\nitems:\n"
    for cid, status in rows:
        body += (f"  - id: {cid}\n"
                 f"    title: fixture item {cid}\n"
                 f"    status: {status}\n"
                 f"    priority: 3\n")
    path = os.path.join(proj, ".methodology", "work-ledger.md")
    _inc6_write(path, body)
    return path


# --- E6: --emit-context ------------------------------------------------

def test_inc6_emit_context_seven_fields_readonly(tmp_path, monkeypatch):
    """INC6-E6: EXACTLY the seven design-enumerated fields; the
    ledger map carries the §4(a) advisory marker; READ-ONLY
    (byte-identical tree, .tmp included). Degraded surfaces stay
    in-envelope: governance-version drift is reported, non-unique /
    missing splice anchors read ambiguous/missing with WARN carriage
    — and the envelope still has exactly seven keys."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)
    before = _inc6b_tree_bytes(proj)

    env = json.loads(governance_check._tr_emit_context(pentad, proj))

    # Exactly the seven fields — no eighth, none missing.
    assert set(env.keys()) == _INC6B_SEVEN_FIELDS, sorted(env.keys())
    # Field 1: the State counter, by the shared parse family.
    assert env["session_counter"] == n
    # Field 2: single agreeing value on the pristine copy — no drift.
    gov_text = json.dumps(env["governance_version"])
    assert "drift" not in gov_text.replace('"drift": null', "")
    # Field 3: the fixture seed commit carries the S{n} token, so the
    # anchor resolves and zero commits follow it.
    commits = env["commits_since_tr"]
    assert isinstance(commits, dict) and commits.get("count") == 0, \
        commits
    # Field 4: the advisory marker — §4(a)'s quoted bound, verbatim.
    ledger_text = json.dumps(env["ledger_reconciliation_advisory"])
    assert "a suggestion list, never a close-list" in ledger_text
    # Field 5: a bump class is recommended.
    bump_text = json.dumps(env["bump_recommendation"])
    assert any(c in bump_text for c in ("Patch", "Minor", "Major"))
    # Field 6: INC5 is WIRED in this tree — the probe must have
    # found it (an unconditional 'unwired' INFO would be a defect).
    assert "unwired" not in json.dumps(env["cap_utilization"])
    # Field 7: every table anchor resolves unique on the live copy.
    splice_text = json.dumps(env["splice_anchors"])
    assert "ambiguous" not in splice_text
    assert '"missing"' not in splice_text
    # READ-ONLY GUARANTEE: nothing written anywhere (incl. .tmp).
    assert _inc6b_tree_bytes(proj) == before

    # Degraded tree: duplicate '## Metrics', rename
    # '## Dependencies', add a DISAGREEING second version line.
    state_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["state"])
    text = _inc6_read(state_path)
    text = re.sub(r"(?m)^## Dependencies$",
                  "## Dependencies renamed-w5b", text, count=1)
    _inc6_write(state_path, text + "\n## Metrics\n")
    const_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["constitution"])
    _inc6_write(const_path, _inc6_read(const_path)
                + "\nGovernance version: 9.99.9\n")

    env2 = json.loads(governance_check._tr_emit_context(pentad, proj))
    assert set(env2.keys()) == _INC6B_SEVEN_FIELDS
    gov2 = json.dumps(env2["governance_version"])
    assert "9.99.9" in gov2 and "drift" in gov2.lower()
    splice2 = json.dumps(env2["splice_anchors"])
    assert "ambiguous" in splice2 and "missing" in splice2
    assert "## Metrics" in splice2 and "## Dependencies" in splice2
    assert "WARN" in splice2

    # First-ported-TR branch: a repo whose history carries NO S{n}
    # subject token -> null count + a note.
    proj2 = tmp_path / "proj2"
    proj2.mkdir()
    shutil.copytree(_INC6_REAL_PENTAD, proj2 / "pentad")
    proj2_s = str(proj2)
    _inc6_git(proj2_s, "init", "-q")
    _inc6_git(proj2_s, "config", "user.name", "w5b")
    _inc6_git(proj2_s, "config", "user.email", "w5b@fixture")
    _inc6_git(proj2_s, "add", "-A")
    _inc6_git(proj2_s, "commit", "-qm", "fixture seed, tokenless")
    env3 = json.loads(governance_check._tr_emit_context(
        str(proj2 / "pentad"), proj2_s))
    commits3 = env3["commits_since_tr"]
    assert isinstance(commits3, dict) and commits3.get("count") is None
    note3 = json.dumps(commits3)
    assert "first ported TR" in note3


# --- E7: --scaffold -----------------------------------------------------

def test_inc6_scaffold_contract(tmp_path, monkeypatch):
    """INC6-E7: one fence pair per _TR_FENCE_DOC row; deterministic
    prefills ONLY (meta = counter+1 + date; the advanced counter row
    inside state.carry_forward); every other body EMPTY (hints live
    strictly outside — B1 made mechanical); per-fence op + target
    anchor hinted outside; C16 LEDGER wording present and the
    superseded 'Roadmap Backlog' phrase ABSENT; author-once: a
    non-empty bundle is never overwritten and the refusal leaves the
    authored bytes untouched."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)

    res = governance_check._tr_scaffold(pentad)
    assert any(r.startswith("PASS [tr-scaffold]") for r in res), res
    assert not any(r.startswith("FAIL") for r in res), res

    bundle_path = os.path.join(pentad, ".tr-session.md")
    text = _inc6_read(bundle_path)
    pairs, outside = _inc6b_fences(text)
    names = [name for name, _ in pairs]
    table = governance_check._TR_FENCE_DOC
    # One pair per table row — no extras, no dupes, none missing.
    assert sorted(names) == sorted(table.keys()), names

    bodies = dict(pairs)
    # meta prefill: session = counter+1 (never the stale counter),
    # plus an ISO date.
    assert re.search(rf"\bS?{n + 1}\b", bodies["meta"])
    assert not re.search(rf"\bS?{n}\b", bodies["meta"])
    assert re.search(r"\d{4}-\d{2}-\d{2}", bodies["meta"])
    # carry_forward prefill: the ADVANCED counter row, readable by
    # the same 'Last session' parse family E2 consumes (B5:
    # bundle-side only — State.md itself is pinned elsewhere).
    cf_m = governance_check._TR_FIELD_PARSE["last_session"][1].search(
        bodies["state.carry_forward"])
    assert cf_m is not None and int(cf_m.group(1)) == n + 1
    # Every OTHER body is empty — narrative is never pre-authored,
    # and no hint comment leaks inside a fence body.
    for name, body in pairs:
        if name in ("meta", "state.carry_forward"):
            assert "<!--" not in body
            continue
        assert body.strip() == "", (name, body)
    # Bump-recommendation echo (E6 field 5, empty-inventory form).
    rec_class, _ = governance_check.classify_version_bump(pentad, [])
    assert rec_class in text
    # Mechanical hints OUTSIDE bodies: per bound fence the target
    # section anchor appears in the hint text.
    for name, binding in table.items():
        assert name in outside, name
        if binding is not None:
            _family, anchor = binding
            assert anchor in outside, (name, anchor)
    # C16: ledger wording in; the superseded phrase out (test-pinned
    # by the spec).
    assert ".methodology/work-ledger.md" in outside
    assert "Roadmap Backlog" not in text

    # AUTHOR-ONCE: author into a fence, then re-scaffold — refused,
    # bytes untouched, no force path.
    authored = text.replace(
        "<!-- tr:history.entry -->\n",
        "<!-- tr:history.entry -->\nprecious inline witness line\n",
        1)
    _inc6_write(bundle_path, authored)
    res2 = governance_check._tr_scaffold(pentad)
    assert any(r.startswith("FAIL [tr-scaffold]") for r in res2), res2
    assert not any(r.startswith("PASS") for r in res2), res2
    assert _inc6_read(bundle_path) == authored


# --- E8: --emit-prelude -------------------------------------------------

def test_inc6_prelude_contents_and_stamp(tmp_path, monkeypatch):
    """INC6-E8: .tmp/tr-prelude.md assembles the four content blocks
    (PSCOS S/C/O, the Constitution Truth Ritual section, the four
    primaries' Header Synopses, the run-time fence list) and stamps
    the header with the CURRENT counter S{N} (a +1 stamp would read
    permanently stale to E2's freshness check). A missing source
    block FAILs loudly and no fresh-stamped partial prelude is left
    behind."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)

    res = governance_check._tr_emit_prelude(pentad, proj)
    assert any(r.startswith("PASS [tr-prelude]") for r in res), res
    prelude_path = os.path.join(proj, ".tmp", "tr-prelude.md")
    pre = _inc6_read(prelude_path)
    first_line = pre.split("\n", 1)[0]

    # S{N} stamp: the CURRENT counter, on the header line.
    assert re.search(rf"\bS{n}\b", first_line), first_line
    assert not re.search(rf"\bS{n + 1}\b", first_line), first_line

    # (1) PSCOS Standards/Criteria/Operation — the doc's own '## '
    # heading lines, plus body evidence for one section.
    pscos_lines = _inc6_read(
        os.path.join(pentad, "PSCOS.md")).split("\n")
    for token in ("Standards", "Criteria", "Operation"):
        heads = [ln for ln in pscos_lines
                 if ln.startswith("## ")
                 and re.search(rf"\b{token}\b", ln)]
        assert len(heads) == 1, (token, heads)
        assert heads[0] in pre, heads[0]
    std_head = next(ln for ln in pscos_lines
                    if ln.startswith("## ") and "Standards" in ln)
    idx = pscos_lines.index(std_head)
    body_line = next(ln for ln in pscos_lines[idx + 1:] if ln.strip())
    assert body_line in pre

    # (2) the Constitution '## The Truth Ritual' section.
    assert "## The Truth Ritual" in pre

    # (3) the four splice-target primaries' Header Synopses — each
    # doc's opening blockquote block, verbatim.
    for family in ("state", "handoff", "history", "roadmap"):
        doc_lines = _inc6_read(os.path.join(
            pentad,
            governance_check._TR_DOC_PATHS[family])).split("\n")
        q = next(i for i, ln in enumerate(doc_lines)
                 if ln.startswith(">"))
        block = []
        while q < len(doc_lines) and doc_lines[q].startswith(">"):
            block.append(doc_lines[q])
            q += 1
        assert "\n".join(block) in pre, family

    # (4) the canonical fence list, read from _TR_FENCE_DOC.
    for name in governance_check._TR_FENCE_DOC:
        assert f"tr:{name}" in pre, name

    # Missing-block failure: no PSCOS -> FAIL, and no fresh-stamped
    # partial prelude appears.
    second = tmp_path / "second"
    second.mkdir()
    proj2, pentad2, _n2 = _inc6_project(second)
    os.remove(os.path.join(pentad2, "PSCOS.md"))
    res2 = governance_check._tr_emit_prelude(pentad2, proj2)
    assert any(r.startswith("FAIL [tr-prelude]") for r in res2), res2
    assert not any(r.startswith("PASS") for r in res2), res2
    assert not os.path.isfile(
        os.path.join(proj2, ".tmp", "tr-prelude.md"))


# --- E9: tr-apply CLI ---------------------------------------------------

def test_inc6_cli(tmp_path, monkeypatch):
    """INC6-E9: pentad resolution (omitted arg -> _find_pentad
    sibling discovery; relative 'pentad/' arg -> root via
    _project_root) and the 0/1 exit contract per mode: modes
    complete = 0; validation failure / author-once refusal /
    zero-strike close = 1. Runs the fixture-copied script so
    resolution lands on the fixture tree, never the real one."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6b_cli_project(tmp_path)

    # Mode --emit-context, NO pentad arg: sibling resolution + 0.
    p = _inc6b_run(proj, "tr-apply", "--emit-context")
    assert p.returncode == 0, (p.stdout, p.stderr)
    env = json.loads(p.stdout)
    assert env["session_counter"] == n
    assert set(env.keys()) == _INC6B_SEVEN_FIELDS

    # Mode --emit-prelude, RELATIVE 'pentad/' arg: the root resolves
    # to the fixture project (trailing-slash normalization) and the
    # prelude lands under ITS .tmp/.
    p = _inc6b_run(proj, "tr-apply", "pentad/", "--emit-prelude")
    assert p.returncode == 0, (p.stdout, p.stderr)
    assert os.path.isfile(os.path.join(proj, ".tmp", "tr-prelude.md"))

    # Default transaction and --dry-run with NO bundle: validation
    # failure -> 1 (diagnostics on stdout).
    p = _inc6b_run(proj, "tr-apply", "pentad/")
    assert p.returncode == 1, (p.returncode, p.stdout)
    assert "FAIL" in p.stdout
    p = _inc6b_run(proj, "tr-apply", "pentad/", "--dry-run")
    assert p.returncode == 1, (p.returncode, p.stdout)

    # Mode --scaffold: completion 0; author-once refusal 1.
    p = _inc6b_run(proj, "tr-apply", "pentad/", "--scaffold")
    assert p.returncode == 0, (p.stdout, p.stderr)
    p = _inc6b_run(proj, "tr-apply", "pentad/", "--scaffold")
    assert p.returncode == 1, (p.returncode, p.stdout)

    # Mode --close: successful unique strike 0; zero-hit id 1.
    _inc6b_seed_ledger(proj, [("L-9905", "OPEN")])
    p = _inc6b_run(proj, "tr-apply", "pentad/", "--close",
                   "L-9905@abc1234:fixture outcome")
    assert p.returncode == 0, (p.returncode, p.stdout)
    p = _inc6b_run(proj, "tr-apply", "pentad/", "--close",
                   "L-77742@abc1234:no such id")
    assert p.returncode == 1, (p.returncode, p.stdout)


# --- E10: --close / strike scope ---------------------------------------

def test_inc6_close_strike_scope(tmp_path, monkeypatch):
    """INC6-E10: ledger id-row strike OK; legacy terminal-status
    Roadmap entry strike OK; a LIVE intent-tier FI bullet is REFUSED
    (never mechanically struck); the engine raises AnchorError on
    ambiguous or zero matches. No commit and nothing staged; only
    the two strike surfaces change."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)
    ledger_path = _inc6b_seed_ledger(proj, [("L-9901", "OPEN")])
    rd_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["roadmap"])
    _inc6_write(rd_path, _inc6_read(rd_path).rstrip("\n") + (
        "\n- R-9901 legacy fixture entry — SUPERSEDED by the "
        "fixture harness\n"
        "- R-9902 live future-intent fixture bullet, no terminal "
        "token\n"))
    _inc6_git(proj, "add", "-A")
    _inc6_git(proj, "commit", "-qm", "fixture strike surfaces")
    head = _inc6_head(proj)
    before = _inc6b_tree_bytes(proj)

    # (a) ledger strike OK: status flips terminal, the mechanical
    # stamp carries sha + outcome, the title row survives.
    res = governance_check._tr_close(
        pentad, "L-9901@abc1234:fixture outcome line",
        project_root=proj)
    assert any(r.startswith("PASS [tr-close]") for r in res), res
    led = _inc6_read(ledger_path)
    block = led[led.index("- id: L-9901"):]
    assert re.search(r"(?m)^\s*status: CLOSED\b", block)
    assert "abc1234" in block and "fixture outcome line" in block
    assert "title: fixture item L-9901" in block

    # (b) legacy terminal-status Roadmap strike OK: rewritten in
    # place with the stamp; the entry text is retained, not deleted.
    res = governance_check._tr_close(
        pentad, "R-9901@deadbee:legacy row retired",
        project_root=proj)
    assert any(r.startswith("PASS [tr-close]") for r in res), res
    rd = _inc6_read(rd_path)
    assert "R-9901 legacy fixture entry" in rd
    assert "deadbee" in rd and "legacy row retired" in rd

    # (c) LIVE intent-tier FI bullet: REFUSED, byte-untouched.
    rd_before = _inc6_read(rd_path)
    res = governance_check._tr_close(
        pentad, "R-9902@deadbee:must not strike",
        project_root=proj)
    assert any(r.startswith("FAIL [tr-close]") and "REFUSED" in r
               for r in res), res
    assert not any(r.startswith("PASS") for r in res), res
    assert _inc6_read(rd_path) == rd_before
    assert "must not strike" not in rd_before

    # (d) the engine: ambiguous and zero matches raise AnchorError
    # on BOTH surfaces — fail loud, never guess.
    two = "- L-1 CLOSED alpha\n- L-1 CLOSED beta\n"
    with pytest.raises(governance_check.AnchorError):
        governance_check._rewrite_closure_bullet(
            two, "L-1", "struck", surface="roadmap")
    with pytest.raises(governance_check.AnchorError):
        governance_check._rewrite_closure_bullet(
            two, "L-1", "struck", surface="ledger")
    with pytest.raises(governance_check.AnchorError):
        governance_check._rewrite_closure_bullet(
            two, "L-404", "struck", surface="ledger")

    # No commit, nothing staged; only the two strike surfaces moved.
    assert _inc6_head(proj) == head
    assert _inc6_git(proj, "diff", "--cached",
                     "--name-only").stdout.strip() == ""
    after = _inc6b_tree_bytes(proj)
    changed = {k for k in set(before) | set(after)
               if before.get(k) != after.get(k)}
    assert changed == {
        os.path.join(".methodology", "work-ledger.md"),
        os.path.join("pentad",
                     governance_check._TR_DOC_PATHS["roadmap"]),
    }, changed


# --- E11 (U22): advisory exit-code contract ----------------------------

def test_inc6_advisory_exit_codes(tmp_path, monkeypatch, capsys):
    """INC6-E11 (U22): all five advisory arms exit 1 iff at least
    one HIGH-class FAIL is present, else 0 (partition via
    _CHECK_SEVERITY, unmapped -> HIGH). Pins the historical
    always-exit-0 bug both through monkeypatched result seams (each
    arm, both directions — pre-E11 code raises NO SystemExit at
    all) and through one real end-to-end run (check-tr on a
    memory-less fixture MUST exit 1). A LOW-class FAIL and a bare
    WARN must NOT trip exit 1 — the contract is HIGH-only, not
    any-FAIL."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)

    def run_main(argv):
        monkeypatch.setattr(sys, "argv",
                            ["governance_check.py", *argv])
        with pytest.raises(SystemExit) as exc:
            governance_check.main()
        capsys.readouterr()
        return exc.value.code

    clean = ["PASS [w5b-fixture]: clean"]
    high = ["FAIL [w5b-unmapped-fixture]: broken"]

    # check-tr (mapped-HIGH tag on the FAIL side).
    monkeypatch.setattr(governance_check, "check_tr_execution",
                        lambda *a, **k: ["PASS [tr-exec]: clean"])
    assert run_main(["check-tr", pentad]) == 0
    monkeypatch.setattr(governance_check, "check_tr_execution",
                        lambda *a, **k: ["FAIL [tr-exec]: broken"])
    assert run_main(["check-tr", pentad]) == 1

    # check-debrief.
    monkeypatch.setattr(governance_check, "check_debrief_mechanical",
                        lambda *a, **k: list(clean))
    assert run_main(["check-debrief", pentad]) == 0
    monkeypatch.setattr(governance_check, "check_debrief_mechanical",
                        lambda *a, **k: list(high))
    assert run_main(["check-debrief", pentad]) == 1

    # check-phase-c (six wired checks; one carries the outcome).
    for fn in ("check_consistency", "check_temporal",
               "check_placement", "check_parameters",
               "check_state_metrics"):
        monkeypatch.setattr(governance_check, fn,
                            lambda *a, **k: [])
    monkeypatch.setattr(governance_check, "check_completeness",
                        lambda *a, **k: list(clean))
    assert run_main(["check-phase-c", pentad]) == 0
    monkeypatch.setattr(governance_check, "check_completeness",
                        lambda *a, **k: list(high))
    assert run_main(["check-phase-c", pentad]) == 1

    # check-gdp.
    monkeypatch.setattr(governance_check, "check_design_gdp",
                        lambda *a, **k: list(clean))
    assert run_main(["check-gdp", proj]) == 0
    monkeypatch.setattr(governance_check, "check_design_gdp",
                        lambda *a, **k: list(high))
    assert run_main(["check-gdp", proj]) == 1

    # check-inventory.
    monkeypatch.setattr(governance_check,
                        "check_inventory_completeness",
                        lambda *a, **k: list(clean))
    assert run_main(["check-inventory", proj]) == 0
    monkeypatch.setattr(governance_check,
                        "check_inventory_completeness",
                        lambda *a, **k: list(high))
    assert run_main(["check-inventory", proj]) == 1

    # Partition sharpness: LOW-mapped FAIL (the cap class is LOW by
    # INC5 construction) and a bare WARN both exit 0 — an any-FAIL
    # implementation dies here.
    monkeypatch.setattr(
        governance_check, "check_design_gdp",
        lambda *a, **k: ["FAIL [tr-entry-caps]: fixture over-cap"])
    assert run_main(["check-gdp", proj]) == 0
    monkeypatch.setattr(
        governance_check, "check_design_gdp",
        lambda *a, **k: ["WARN [w5b-unmapped-fixture]: warn only"])
    assert run_main(["check-gdp", proj]) == 0

    # REAL end-to-end pins (no seams): a memory-less fixture tree
    # fails check-tr HIGH -> exit 1 (the literal historical
    # always-exit-0 shape); check-gdp and check-inventory on the
    # clean fixture exit 0 through the same wiring.
    p = _inc6b_run_real("check-tr", pentad, cwd=proj)
    assert p.returncode == 1, (p.returncode, p.stdout, p.stderr)
    assert "memory.md not found" in p.stdout
    p = _inc6b_run_real("check-gdp", proj, cwd=proj)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    p = _inc6b_run_real("check-inventory", proj, cwd=proj)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)


# --- E12 (U26): check-scratchpad standalone -----------------------------

def test_inc6_check_scratchpad_standalone(tmp_path, monkeypatch):
    """INC6-E12 (U26): default GST-14 derivation (counter ->
    dev/scratchpad-s{N}.md) with the reused G52 glob fallback; an
    explicit path OVERRIDES the derivation (both directions);
    --scaffold writes the counter+1 canonical skeleton, which
    self-validates, and refuses overwrite; exits ride the E11
    contract."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6b_cli_project(tmp_path)
    dev = os.path.join(proj, "dev")

    # G52 glob fallback through the standalone surface: only an
    # off-convention pad exists -> WARN naming it, exit 0.
    _inc6_write(os.path.join(dev, "scratchpad-notes.md"), "notes\n")
    p = _inc6b_run(proj, "check-scratchpad")
    assert p.returncode == 0, (p.returncode, p.stdout)
    assert "WARN [scratchpad]" in p.stdout
    assert "scratchpad-notes.md" in p.stdout

    # Default derivation: the canonical pad at the GST-14 path.
    _inc6_write(os.path.join(dev, f"scratchpad-s{n}.md"),
                _inc6b_pad(n))
    p = _inc6b_run(proj, "check-scratchpad")
    assert p.returncode == 0, (p.returncode, p.stdout)
    assert "PASS [scratchpad]" in p.stdout

    # Explicit path OVERRIDES the (currently healthy) derivation: a
    # broken explicit target must FAIL-exit 1 even though the
    # default pad validates...
    bad = os.path.join(proj, "elsewhere", "scratchpad-s5.md")
    _inc6_write(bad, "no checkpoints here\n")
    p = _inc6b_run(proj, "check-scratchpad", bad)
    assert p.returncode == 1, (p.returncode, p.stdout)
    assert "FAIL [scratchpad]" in p.stdout
    # ...and a valid explicit target passes on its own.
    good = os.path.join(proj, "elsewhere", "scratchpad-s6.md")
    _inc6_write(good, _inc6b_pad(6))
    p = _inc6b_run(proj, "check-scratchpad", good)
    assert p.returncode == 0, (p.returncode, p.stdout)

    # --scaffold: the next-session (counter+1) skeleton at the same
    # derivation; it must validate against the format check itself.
    skel = os.path.join(dev, f"scratchpad-s{n + 1}.md")
    assert not os.path.exists(skel)
    p = _inc6b_run(proj, "check-scratchpad", "--scaffold")
    assert p.returncode == 0, (p.returncode, p.stdout)
    skel_text = _inc6_read(skel)
    assert re.search(rf"\bS{n + 1}\b", skel_text)
    p = _inc6b_run(proj, "check-scratchpad", skel)
    assert p.returncode == 0, (p.returncode, p.stdout)
    # Overwrite refusal: exit 1, bytes untouched.
    p = _inc6b_run(proj, "check-scratchpad", "--scaffold")
    assert p.returncode == 1, (p.returncode, p.stdout)
    assert "FAIL [scratchpad]" in p.stdout
    assert _inc6_read(skel) == skel_text


# --- E13: Truth-Ritual.sh -----------------------------------------------

def test_inc6_wrapper(tmp_path, monkeypatch):
    """INC6-E13: the REAL wrapper parses (bash -n); a dry
    choreography run against a fixture copy invokes the Step-Zero
    steps in the spec order, exits 0, emits the spec-fixed closing
    echo, and writes ONLY the three sanctioned gitignored outputs
    (scaffold bundle, next-session skeleton, prelude) — every other
    byte in the tree survives identically."""
    _inc6_env(monkeypatch)
    p = subprocess.run(["bash", "-n", _INC6B_WRAPPER],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr

    proj, pentad, n = _inc6b_cli_project(tmp_path, wrapper=True)
    _inc6_write(os.path.join(proj, "dev", f"scratchpad-s{n}.md"),
                _inc6b_pad(n))
    # The wrapper invokes bare `python`: pin it to THIS interpreter.
    shim = tmp_path / "bin"
    shim.mkdir()
    os.symlink(sys.executable, shim / "python")
    env = _inc6b_env()
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"

    before = _inc6b_tree_bytes(proj)
    p = subprocess.run(["bash", "Truth-Ritual.sh"], cwd=proj,
                       capture_output=True, text=True, env=env)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)

    # Choreography order (spec steps 2-8, by first occurrence).
    tokens = ["--emit-context", "--emit-prelude", "check-scratchpad",
              "rotate-anti-bloat", "--scaffold",
              "read .tmp/tr-prelude.md ONLY"]
    idx = [p.stdout.find(t) for t in tokens]
    assert all(i >= 0 for i in idx), list(zip(tokens, idx, strict=True))
    assert idx == sorted(idx), list(zip(tokens, idx, strict=True))
    # The spec-fixed closing echo, verbatim.
    assert ("Step 1: read .tmp/tr-prelude.md ONLY. Author the "
            "fences inline. Then run: python governance_check.py "
            "tr-apply pentad/") in p.stdout

    # Sanctioned writes ONLY.
    after = _inc6b_tree_bytes(proj)
    sanctioned = {
        os.path.join("pentad", ".tr-session.md"),
        os.path.join(".tmp", "tr-prelude.md"),
        os.path.join("dev", f"scratchpad-s{n + 1}.md"),
    }
    changed = {k for k in set(before) | set(after)
               if before.get(k) != after.get(k)}
    assert changed == sanctioned, changed
    for rel in sanctioned:
        assert os.path.isfile(os.path.join(proj, rel)), rel


# --- E14: .gitignore transient rules ------------------------------------

def test_inc6_gitignore():
    """INC6-E14: the three transient paths are ignored in the REAL
    repo (read-only `git check-ignore` probes), each root-anchored
    rule appears exactly once (idempotence — no duplicates), and a
    tracked control path is NOT ignored (the probe is not
    vacuous)."""
    for rel in ("memory.md", "pentad/.tr-session.md",
                "pentad/.baseline.json"):
        p = subprocess.run(
            ["git", "-C", _INC2_PROJECT_ROOT, "check-ignore", "-q",
             rel],
            capture_output=True, text=True, env=_inc6b_env())
        assert p.returncode == 0, (rel, p.returncode, p.stderr)
    control = subprocess.run(
        ["git", "-C", _INC2_PROJECT_ROOT, "check-ignore", "-q",
         "governance_check.py"],
        capture_output=True, text=True, env=_inc6b_env())
    assert control.returncode == 1, control.returncode
    lines = _inc6_read(
        os.path.join(_INC2_PROJECT_ROOT, ".gitignore")).split("\n")
    for rule in ("/memory.md", "/pentad/.tr-session.md",
                 "/pentad/.baseline.json"):
        assert lines.count(rule) == 1, (rule, lines.count(rule))


# --- B5: Step-Zero modes never write State ------------------------------

def test_inc6_step_zero_never_writes_state(tmp_path, monkeypatch):
    """Boundary B5 (the counter single-writer pin): emit-context,
    scaffold, prelude and BOTH successful --close surfaces leave
    State.md byte-identical — the live counter advance has exactly
    one writer, the transaction splice."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)
    _inc6b_seed_ledger(proj, [("L-9901", "OPEN")])
    rd_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["roadmap"])
    _inc6_write(rd_path, _inc6_read(rd_path).rstrip("\n")
                + "\n- R-9901 legacy fixture entry — SUPERSEDED\n")
    state_path = os.path.join(
        pentad, governance_check._TR_DOC_PATHS["state"])
    with open(state_path, "rb") as f:
        state_before = f.read()

    steps = [
        ("emit-context",
         lambda: governance_check._tr_emit_context(pentad, proj)),
        ("scaffold",
         lambda: governance_check._tr_scaffold(pentad)),
        ("prelude",
         lambda: governance_check._tr_emit_prelude(pentad, proj)),
        ("close-ledger",
         lambda: governance_check._tr_close(
             pentad, "L-9901@abc1234:done", project_root=proj)),
        ("close-roadmap",
         lambda: governance_check._tr_close(
             pentad, "R-9901@abc1234:done", project_root=proj)),
    ]
    for label, step in steps:
        out = step()
        # Every step here is the SUCCESS path (a failure short-cut
        # would make the byte-pin vacuous).
        if isinstance(out, list):
            assert not any(r.startswith("FAIL") for r in out), \
                (label, out)
        with open(state_path, "rb") as f:
            assert f.read() == state_before, label


# --- E18: debrief SD-4 routing wording ----------------------------------

def test_inc6_debrief_routing_wording(tmp_path, monkeypatch):
    """INC6-E18 (CC-16b/H5): the emitted SD-1->SD-4 next-step
    payload routes actionable G-items to the backlog of record
    (.methodology/work-ledger.md); the superseded string 'File
    G-items to Roadmap' appears NOWHERE in the emitted payload, and
    the post-edit source resolver reads 0."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)

    p = _inc6b_run_real("check-debrief", pentad, cwd=proj)
    assert p.stdout.strip(), (p.returncode, p.stderr)
    payload = json.loads(p.stdout)
    assert "File G-items to Roadmap" not in p.stdout
    sd4 = [item for item in payload["next"] if "SD-4" in item]
    assert len(sd4) == 1, payload["next"]
    assert ".methodology/work-ledger.md" in sd4[0]
    assert "G-items" in sd4[0]

    # The E18 post-edit resolver, verbatim: zero occurrences in gc.
    assert _inc6_read(_INC6B_GC).count("File G-items to Roadmap") == 0


# =====================================================================
# --- L-32 INC6 W5-TFIX2: fix-slate acceptance oracles ----------------
# Regression pins for the three W5-TESTS-A reported defects
# (.tmp/governance-port/gate/w5-slot-e-result.json): (1) the
# rotation/anti-compression pincer, (2) the DIMENSION DISJOINTNESS
# substring false positive, (3) the scratchpad in-transaction
# chicken-and-egg. Expected outcomes derive from INC6.md (E2/E4/E5)
# and the dispatched fix contract, never from observed code behavior.
# Fixtures follow the TESTS-A conventions: tmp_path copytree pentads
# in throwaway git repos, live tree read-only.
# =====================================================================


def _inc6_extract_newest_block(archive_text, below=None):
    """Newest '### Session k' block (optionally k < below) from an
    archive doc — provenance markers stripped, trailing separator
    trimmed — for re-inflation into a primary (the pre-rotation
    live shape). Returns (k, block_text)."""
    lines = archive_text.split("\n")
    heads = [(i, int(m.group(1))) for i, ln in enumerate(lines)
             for m in [re.match(r"^### Session (\d+)\b", ln)] if m]
    if below is not None:
        heads = [(i, k) for i, k in heads if k < below]
    assert heads, "no archived session block to re-inflate"
    i, k = max(heads, key=lambda t: t[1])
    end = len(lines)
    for j in range(i + 1, len(lines)):
        if lines[j].startswith(("### ", "## ")):
            end = j
            break
    block = [ln for ln in lines[i:end]
             if "<!-- rotated from" not in ln]
    while block and block[-1].strip() in ("", "---"):
        block.pop()
    return k, "\n".join(block)


def _inc6_insert_at_section_end(path, anchor, block):
    """Insert a block as the LAST content of a unique '## ' section
    (immediately before the next section heading, or at EOF)."""
    lines = _inc6_read(path).split("\n")
    s, e = governance_check._tr_locate_section(lines, anchor)
    lines[e:e] = block.split("\n") + [""]
    _inc6_write(path, "\n".join(lines))


def _inc6_reinflate_rotation_candidates(proj, pentad):
    """PINCER fixture prep — reconstruct the pre-rotation live
    corpus on an UNDRAINED copy: the newest archived History entry
    goes back under '## Session Archive' (below the live newest);
    the newest archived Recent-Sessions entry older than every live
    RS session goes back at the '## Recent Sessions' end
    (descending order intact). With the live S{n} History entry,
    the three live RS entries and the live S{n} DISCOVERIES block
    this yields the dispatched census — 2+ History sessions, 4+ RS
    sessions, a prior-session SLL block — ALL of which age at
    S{n+1} and must rotate IN-transaction on the clean path.
    Committed (subject carries no S-token, which the --grep=S
    session-commit discovery must not adopt) so the step-2
    clean-tree preflight passes."""
    doc = governance_check._TR_DOC_PATHS
    arc = governance_check._TR_ARCHIVE_PATHS
    _, hist_block = _inc6_extract_newest_block(
        _inc6_read(os.path.join(pentad, arc["history"])))
    _inc6_insert_at_section_end(
        os.path.join(pentad, doc["history"]),
        "## Session Archive", hist_block)
    handoff_txt = _inc6_read(os.path.join(pentad, doc["handoff"]))
    live_rs = [int(m.group(1)) for m in re.finditer(
        r"(?m)^### Session (\d+)\b", handoff_txt)]
    _, rs_block = _inc6_extract_newest_block(
        _inc6_read(os.path.join(pentad, arc["handoff"])),
        below=min(live_rs))
    _inc6_insert_at_section_end(
        os.path.join(pentad, doc["handoff"]),
        "## Recent Sessions", rs_block)
    _inc6_git(proj, "add", "-A")
    _inc6_git(proj, "commit", "-qm",
              "fixture pincer seeding (candidates re-inflated)")


def test_inc6_live_shape_apply_clean(tmp_path, monkeypatch):
    """THE PINCER REGRESSION — the fix slate's acceptance oracle,
    on the literal live shape: rotation candidates present (2+
    History sessions, 4+ Handoff Recent-Sessions entries, a
    prior-session SLL block), the in-flight pad present, NO
    prior-session pad, NO hand-draining. A FULL apply
    (_tr_apply_transaction + _tr_finalize) must complete CLEANLY:
    no rollback (a surviving pincer arm reds the assert with its
    trigger lines), the rotation executed IN-transaction (the
    History archive gains the aged S{n} entry inside the commit's
    own tree), the tr(S{n+1}) commit lands, and a post-apply
    rotate-anti-bloat re-dry-run reports 0 candidates."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)  # NO drain
    _inc6_reinflate_rotation_candidates(proj, pentad)
    _inc6_seed_pads(proj, n, prior=False, current=True)
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))

    doc = governance_check._TR_DOC_PATHS
    arc = governance_check._TR_ARCHIVE_PATHS
    hist_p = os.path.join(pentad, doc["history"])
    hist_a = os.path.join(pentad, arc["history"])
    # Fixture-shape guards: the dispatched candidate census really
    # holds, so a clean pass can never be vacuous.
    assert len(re.findall(r"(?m)^### Session \d+",
                          _inc6_read(hist_p))) >= 2
    rs_lines = _inc6_read(
        os.path.join(pentad, doc["handoff"])).split("\n")
    s, e = governance_check._tr_locate_section(
        rs_lines, "## Recent Sessions")
    assert len([ln for ln in rs_lines[s:e]
                if re.match(r"^### Session \d+", ln)]) >= 4
    assert f"Session {n} DISCOVERIES:" in _inc6_read(
        os.path.join(pentad, doc["state"]))
    assert os.path.isfile(
        os.path.join(proj, "dev", f"scratchpad-s{n + 1}.md"))
    assert not os.path.isfile(
        os.path.join(proj, "dev", f"scratchpad-s{n}.md"))
    assert f"### Session {n} " in _inc6_read(hist_p)
    assert f"### Session {n} " not in _inc6_read(hist_a)
    head0 = _inc6_head(proj)

    txn = governance_check._tr_apply_transaction(
        pentad, proj, dry_run=False)

    triggers = [r for r in txn["results"]
                if r.startswith("ROLLBACK-TRIGGER")]
    assert (txn["clean"] and not txn["rolled_back"]
            and not triggers), (
        "PINCER: live-shape apply did not complete cleanly — "
        + " || ".join(triggers or txn["results"]))

    fin = governance_check._tr_finalize(txn, pentad, proj)
    assert txn["finalized"], fin

    # Rotation executed IN-transaction: the aged S{n} History
    # entry moved primary -> archive...
    assert f"### Session {n} " in _inc6_read(hist_a)
    assert f"### Session {n} " not in _inc6_read(hist_p)
    assert f"### Session {n + 1} " in _inc6_read(hist_p)
    # ...inside the committed transaction itself (the commit's own
    # tree carries the archived entry — no post-hoc pass).
    committed = _inc6_git(
        proj, "show", "HEAD:pentad/" + arc["history"]).stdout
    assert f"### Session {n} " in committed
    # The tr(S{n+1}) commit landed.
    assert _inc6_head(proj) != head0
    subject = _inc6_git(proj, "log", "-1",
                        "--format=%s").stdout.strip()
    assert subject == f"tr(S{n + 1}): fixture close"
    # Post-apply fixed point: a re-dry-run finds NOTHING left to
    # rotate on the applied tree.
    rot = governance_check.rotate_anti_bloat(pentad, apply=False)
    assert any(r.startswith(
        "SUMMARY [rotate-anti-bloat]: 0 candidate(s)")
        for r in rot), rot


def test_inc6_dimension_disjointness_exact_labels(
        tmp_path, monkeypatch):
    """W5 fix-slate pin (defect 2): DIMENSION DISJOINTNESS judges
    EXACT row labels, never substring containment. The LIVE
    State's Metrics + Governance Health bodies verbatim — the
    'Audit findings' / 'Audit findings closed' prefix pair, the
    canonical REPLACE shape — pass step 1; an IDENTICAL label
    present in both fences still hard-fails, in either
    direction."""
    _inc6_env(monkeypatch)
    pentad_p = tmp_path / "pentad"
    shutil.copytree(_INC6_REAL_PENTAD, pentad_p)
    pentad = str(pentad_p)
    n = governance_check._read_last_session(pentad)
    fences = _inc6_deep_fences(pentad, n + 1)

    # S29 TR hermeticity fix: the live State no longer carries the
    # historical 'Audit findings' Metrics row (the S29 REPLACE
    # slimmed it), so the prefix pair is injected synthetically —
    # the pin (exact-label matching, defect 2) outlives live-content
    # drift instead of harvesting it.
    fences["state.metrics"] += (
        "\n| Audit findings | 42 cumulative | [source: fixture pin] |")
    fences["state.governance_health"] += (
        "\n| Audit findings closed | 7 | — |")
    assert re.search(r"(?m)^\| Audit findings \|",
                     fences["state.metrics"])
    assert re.search(r"(?m)^\| Audit findings closed \|",
                     fences["state.governance_health"])
    assert "Audit-findings" not in fences["state.governance_health"]

    def _validate(f):
        path = _inc6_write_bundle(pentad, f)
        bundle = governance_check._parse_tr_bundle(path)
        return governance_check._validate_tr_bundle(bundle, pentad)

    # (a) Live-verbatim pair: the labels are DISJOINT per
    # _TR_GH_DIMENSIONS — no disjointness diagnostic may emit.
    res = _validate(fences)
    dis = [r for r in res if "DIMENSION DISJOINTNESS" in r]
    assert not dis, dis

    # (b) IDENTICAL metrics-side label injected into the GH fence
    # as a row: exactly one hard-fail, naming THAT label and not
    # its longer sibling.
    f2 = dict(fences)
    f2["state.governance_health"] = (
        f2["state.governance_health"].rstrip("\n")
        + "\n| Audit findings | 999 fixture rows | probe |")
    hits2 = [r for r in _validate(f2) if r.startswith("FAIL")
             and "DIMENSION DISJOINTNESS" in r]
    assert len(hits2) == 1, hits2
    assert "'Audit findings'" in hits2[0], hits2
    assert "'Audit findings closed'" not in hits2[0], hits2

    # (c) Reverse direction: the GH-side label injected into the
    # metrics fence hard-fails naming the FULL longer label.
    f3 = dict(fences)
    f3["state.metrics"] = (
        f3["state.metrics"].rstrip("\n")
        + "\n| Audit findings closed | 1 fixture row | probe |")
    hits3 = [r for r in _validate(f3) if r.startswith("FAIL")
             and "DIMENSION DISJOINTNESS" in r]
    assert len(hits3) == 1, hits3
    assert "'Audit findings closed'" in hits3[0], hits3


def test_inc6_gauntlet_in_transaction_scratchpad_deferral(
        tmp_path, monkeypatch):
    """W5 fix-slate pin (defect 3): with the pad matching the
    CURRENT counter present (the in-transaction shape — post-splice
    the counter equals the in-flight session), the in-transaction
    gauntlet DEFERS the scratchpad checks with one INFO line and
    emits NO scratchpad WARN on ANY axis (tr-exec item 2 AND the
    battery's session-opening residue check — either WARN would be
    NEW vs a pad-less baseline and re-open rollback arm (b)). The
    DEFAULT call still emits the Phase-D.3 WARN — byte-identical
    default path, pinned by set-difference: every divergence is
    deferral machinery."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path)
    _inc6_write(os.path.join(proj, "dev", f"scratchpad-s{n}.md"),
                "in-flight pad\n")

    env_txn = json.loads(governance_check._run_tr_gauntlet(
        pentad, proj, in_transaction=True))
    env_def = json.loads(governance_check._run_tr_gauntlet(
        pentad, proj))

    deferral = [d for d in env_txn["details"]
                if d.startswith("INFO [tr-exec]: scratchpad checks "
                                "deferred")]
    assert len(deferral) == 1, env_txn["details"]
    txn_pad_warns = [d for d in env_txn["details"]
                     if d.startswith("WARN") and "scratchpad" in d]
    assert not txn_pad_warns, txn_pad_warns

    # DEFAULT path: the Phase-D.3 WARN still emits, naming the
    # pad; no deferral INFO leaks onto it.
    def_warn = [d for d in env_def["details"]
                if d.startswith("WARN [tr-exec]: scratchpad")
                and "still exists" in d]
    assert len(def_warn) == 1, env_def["details"]
    assert f"scratchpad-s{n}.md" in def_warn[0], def_warn
    assert not any(
        d.startswith("INFO") and "scratchpad" in d
        and "deferred" in d for d in env_def["details"])

    # Byte-identical default path: the txn side may add ONLY
    # INFO-tier deferral lines; the default side may exceed the
    # txn side ONLY by the deferred checks' own emissions (the
    # scratchpad WARNs, plus the two memory FAILs whose axis the
    # memory-deferral pin owns).
    txn_set = set(env_txn["details"])
    def_set = set(env_def["details"])
    extra_txn = txn_set - def_set
    extra_def = def_set - txn_set
    assert all(d.startswith("INFO") and "deferred" in d
               for d in extra_txn), extra_txn
    assert deferral[0] in extra_txn
    for d in extra_def:
        assert ((d.startswith("WARN") and "scratchpad" in d)
                or "memory" in d), extra_def
    assert def_warn[0] in extra_def


def test_inc6_write_crash_rollback_contained(tmp_path, monkeypatch):
    """W5-f1 regression (the literal proof-round shape): an OSError
    escaping the step-7 write loop must be CONTAINED — FAIL line +
    full rollback + byte-identical restore — never a half-patched
    tree with no restore (pre-fix behavior, VJ-reproduced)."""
    _inc6_env(monkeypatch)
    proj, pentad, n = _inc6_project(tmp_path, drain=True)
    _inc6_seed_pads(proj, n, prior=True, current=True)
    _inc6_write_bundle(pentad, _inc6_deep_fences(pentad, n + 1))
    before = _inc6_tree_bytes(pentad)

    calls = {'n': 0}
    real = governance_check._tr_atomic_write_doc

    def boom(*a, **k):
        calls['n'] += 1
        if calls['n'] == 2:
            raise OSError(28, 'No space left on device')
        return real(*a, **k)

    monkeypatch.setattr(governance_check, '_tr_atomic_write_doc', boom)
    txn = governance_check._tr_apply_transaction(pentad, proj, dry_run=False)
    # >= 2: the injected raise fires on call 2; the rollback then
    # restores THROUGH the same writer (further calls) — the count
    # proves both the crash and the contained restore ran.
    assert calls['n'] >= 2, calls
    assert txn['rolled_back'] and not txn['clean']
    assert any('steps 7-8 crashed' in r for r in txn['results']), \
        [r for r in txn['results'] if r.startswith('FAIL')]
    assert _inc6_tree_bytes(pentad) == before, 'tree not restored'


# ---------------------------------------------------------
# check_sll_cross_reference tests (L-35 ADJ-5; ledger
# L-34(e) scan-region terminator)
# ---------------------------------------------------------
#
# THE LITERAL BUG (H4 blocker evidence; ADJ-5 VJ re-probe):
# the SLL slice in check_sll_cross_reference must end where
# the newest session's block ends. In the live post-TR
# State.md shape the newest 'Session N DISCOVERIES:' block
# is followed WITHIN THE SAME '## Session Learning Log'
# section by header-less drained-residue headline bullets
# of OTHER sessions ('- **S23:** ...', '- **S18:** ...')
# plus a relocation note, and only then by the
# '## Known Issues' tail. A slice that stops only at the
# next 'Session N DISCOVERIES:' marker, the next '## '
# heading, an archive provenance marker, or EOF still
# swallows the intra-section residue and charges its file
# tokens (History_archive.md, PRINCIPLES.md,
# State_reference.md, State_archive.md) against the newest
# session's git diff — a spurious
# '[sll-xref] ... file(s) not in git diff' WARN.
#
# THE DELIMITATION CONTRACT (single-source, shared with the
# cap extractor _tr_entry_lines_state — the R6 rule): in
# the live primary the block ends at the first compressed-
# headline bullet of an OTHER session ('- **S{M}:**',
# M != N); the block's OWN '- **S{N}:**' bullets never end
# it. Prose lines before the first other-session bullet
# (the relocation intro) sit INSIDE the block's slice under
# that contract, so the fixture keeps the intro line free
# of chargeable file tokens and stakes every residue token
# at or after the first other-session bullet.

_SLL_XREF_TAIL_FILES = (
    "History_archive.md",
    "PRINCIPLES.md",
    "State_archive.md",
    "State_reference.md",
)

# Drained residue: still inside '## Session Learning Log',
# directly after the newest block's own bullets — the live
# State.md shape (relocation intro, blank-padded other-
# session headline bullets, trailing relocation note).
# None of its file tokens are in the fixture's S30 diff.
_SLL_XREF_DRAINED_RESIDUE = """\
S18-S23 SLL detail relocated at this session's DMP (loaded on
demand). Headlines preserved here for quick scanning:


- **S23:** audit-framework structural blind spots graduated as
  operational pattern; compressed detail now lives in
  History_archive.md pending review.
- **S19:** Bandwidth Validation invariant (PRINCIPLES.md §5) has
  zero code enforcement — amended to ASPIRATIONAL.
- **S18:** dirname trailing-slash bug recurred fifth time
  (S13->S15->S16->S18).

S18/S19 detail relocated to State_reference.md at S21 DMP; S21-S23
detail relocated at this session's DMP — full text in
`pentad/state/State_archive.md`, full History entries remain
authoritative in History_archive.md / History.md.
"""

_SLL_XREF_STATE_TAIL = """\
## Known Issues

- History rotation keep-1 leaves compressed headlines in History_archive.md pending review
- PRINCIPLES.md consolidation deferred to the next increment

## Dependencies

- State_archive.md is the rotation destination for drained SLL blocks

## Accepted Findings

- (none)
"""


def _sll_xref_repo(tmp_path, sll_bullets):
    """Literal post-TR fixture: a git repo whose only
    S30-greppable commit touches edid_wizard/widget.py, and
    a pentad whose State.md carries 'Session 30 DISCOVERIES:'
    as the LAST (drained/rotated) SLL block — followed,
    still inside '## Session Learning Log', by the drained-
    residue headline bullets and relocation note, then the
    State.md tail sections. Residue + tail hold the H4
    file-token list (History_archive.md, PRINCIPLES.md,
    State_reference.md, State_archive.md) — none of which
    are in the S30 diff."""
    repo = tmp_path / "repo"
    pentad = repo / "pentad"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        cwd=repo, check=True, env=env,
    )
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=repo, check=True, env=env,
    )

    _write(
        pentad / "state" / "State.md",
        "# State\n\n"
        "Last session: S30\n\n"
        "## Session Learning Log\n\n"
        "Session 30 DISCOVERIES:\n\n"
        + sll_bullets
        + "\n"
        + _SLL_XREF_DRAINED_RESIDUE
        + "\n"
        + _SLL_XREF_STATE_TAIL,
    )
    _write(
        pentad / "history" / "History.md",
        "# History\n\n"
        "## Session Archive\n\n"
        "### Session 30 - 2026-07-03\n\n"
        "Work completed: hardened widget descriptor parsing"
        " in edid_wizard/widget.py\n"
        "Decisions made: none\n"
        "State at end: stable, all suites green\n",
    )
    widget = repo / "edid_wizard" / "widget.py"
    _write(widget, "def parse(blob):\n    return blob[:18]\n")
    subprocess.run(
        ["git", "add", "-A"],
        cwd=repo, check=True, env=env,
    )
    subprocess.run(
        ["git", "commit", "-q", "-m", "init"],
        cwd=repo, check=True, env=env,
    )
    widget.write_text(
        "def parse(blob):\n"
        "    if len(blob) < 18:\n"
        "        raise ValueError('short descriptor')\n"
        "    return blob[:18]\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "add", "edid_wizard/widget.py"],
        cwd=repo, check=True, env=env,
    )
    subprocess.run(
        ["git", "commit", "-q", "-m",
         "S30: harden widget descriptor parsing"],
        cwd=repo, check=True, env=env,
    )
    return repo, pentad


def test_sll_xref_drained_tail_not_charged_as_sll_refs(
        tmp_path, monkeypatch):
    """L-34(e) regression, the TRUE literal H4 shape: the
    newest DISCOVERIES block (own '- **S30:**' bullets) is
    followed inside the same section by drained-residue
    headline bullets of OTHER sessions plus a relocation
    note (History_archive.md / PRINCIPLES.md /
    State_reference.md / State_archive.md — none in the S30
    diff), and only then by the '## Known Issues' tail.
    Neither the residue nor the tail may be charged as SLL
    references — no spurious sll-xref 'not in git diff'
    WARN, no result naming the residue/tail files — while
    the block's own in-diff reference (widget.py) still
    cross-checks consistent (PASS). The PASS assertion also
    pins the R6 own-bullet exception: a terminator that
    stops at the block's OWN '- **S30:**' bullets would
    blank the slice and emit nothing at all."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo, pentad = _sll_xref_repo(
        tmp_path,
        "- **S30:** widget descriptor parsing in"
        " edid_wizard/widget.py drops the final block when"
        " the tail is padded\n"
        "- **S30:** bounds handling verified against the"
        " fixture corpus\n",
    )

    results = governance_check.check_sll_cross_reference(
        str(pentad), str(repo)
    )

    spurious = [
        r for r in results
        if "[sll-xref]" in r and "not in git diff" in r
    ]
    assert spurious == [], results
    assert not any(
        name in r
        for r in results
        for name in _SLL_XREF_TAIL_FILES
    ), results
    # The terminator fix must bound the slice, not blank it:
    # the block's own reference still gets cross-checked.
    assert any(
        r.startswith("PASS [sll-xref]")
        and "consistent with git diff" in r
        for r in results
    ), results


def test_sll_xref_fabrication_still_detected_inside_block(
        tmp_path, monkeypatch):
    """Companion pin: terminating the slice at the first
    other-session residue bullet must not blind the check
    INSIDE the block. A fabricated in-block reference
    (phantom_module.py, not in the S30 diff) must be the
    ONLY charged file: exactly one WARN, counting 1 file,
    naming phantom_module.py, never naming the residue/tail
    tokens. (On the unfixed tree the intra-section residue
    is swallowed too — the WARN counts 5 file(s) and the
    ASCII-sorted residue names displace phantom_module.py
    from the truncated top-3 list, so the real fabrication
    is not even named.)"""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo, pentad = _sll_xref_repo(
        tmp_path,
        "- **S30:** reworked phantom_module.py descriptor"
        " emitter\n",
    )

    results = governance_check.check_sll_cross_reference(
        str(pentad), str(repo)
    )

    warns = [
        r for r in results
        if "[sll-xref]" in r and "SLL references" in r
        and "not in git diff" in r
    ]
    assert len(warns) == 1, results
    assert "phantom_module.py" in warns[0], results
    assert "1 file(s)" in warns[0], results
    assert not any(
        name in r
        for r in results
        for name in _SLL_XREF_TAIL_FILES
    ), results
