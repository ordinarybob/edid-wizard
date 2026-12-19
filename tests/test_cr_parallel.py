"""Mutation accounting uses complete, source-bound results only."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

import cr_parallel as runner

if sys.version_info < (3, 11):
    import tomli as tomllib
else:
    import tomllib


def database(file: Path, jobs=("a", "b"), results=()):
    with closing(sqlite3.connect(file)) as db, db:
        db.executescript("""
        CREATE TABLE work_items(job_id TEXT PRIMARY KEY);
        CREATE TABLE mutation_specs(module_path TEXT, job_id TEXT PRIMARY KEY);
        CREATE TABLE work_results(job_id TEXT PRIMARY KEY REFERENCES work_items(job_id),
                                  worker_outcome TEXT, test_outcome TEXT, output TEXT);
        """)
        db.executemany("INSERT INTO work_items VALUES (?)", [(job,) for job in jobs])
        db.executemany("INSERT INTO mutation_specs VALUES ('edid_wizard/model.py', ?)", [(job,) for job in jobs])
        db.executemany("INSERT INTO work_results VALUES (?, ?, ?, ?)", results)


def test_success_commits_all_job_ids(tmp_path):
    master = tmp_path / "master.sqlite"
    database(master)
    runner.bind_session(master, "key")
    assert runner.pending_jobs(master, "key") == ["a", "b"]
    database(tmp_path / runner.DB_NAME, results=[("a", "NORMAL", "KILLED", ""), ("b", "NORMAL", "SURVIVED", "")])
    runner.merge(master, tmp_path, ["a", "b"], 0)
    assert not runner.pending_jobs(master, "key")
    with pytest.raises(ValueError, match="Changed"):
        runner.pending_jobs(master, "old")
    with closing(sqlite3.connect(master)) as db, db:
        db.execute("UPDATE mutation_specs SET module_path='edid_wizard/outdated.py'")
    with pytest.raises(ValueError, match="Changed"):
        runner.pending_jobs(master, "key")


@pytest.mark.parametrize(
    ("code", "last"),
    [
        (7, ("b", "NORMAL", "KILLED", "")),
        (0, None),
        (0, ("other", "NORMAL", "KILLED", "")),
        (0, ("b", "NORMAL", "KILLED", "timeout")),
        (0, ("b", "EXCEPTION", "INCOMPETENT", "")),
        (0, ("b", "NO_TEST", None, "")),
    ],
)
def test_worker_failure_keeps_log_and_does_not_merge(tmp_path, code, last):
    master = tmp_path / "master.sqlite"
    database(master)
    runner.bind_session(master, "key")
    log = tmp_path / "exec.log"
    log.write_text("worker log")
    results = [("a", "NORMAL", "KILLED", "")]
    if last:
        results.append(last)
    database(tmp_path / runner.DB_NAME, results=results)
    with pytest.raises(RuntimeError):
        runner.merge(master, tmp_path, ["a", "b"], code)
    assert log.read_text() == "worker log" and (tmp_path / runner.DB_NAME).is_file()
    assert runner.pending_jobs(master, "key") == ["a", "b"]


def test_unbound_and_empty_sessions_are_not_scores(tmp_path):
    master = tmp_path / "master.sqlite"
    database(master, jobs=())
    with pytest.raises(ValueError, match="Unbound"):
        runner.pending_jobs(master, "k")
    with pytest.raises(ValueError, match="Empty"):
        runner.bind_session(master, "k")


def test_changed_job_id_invalidates_equal_size_plan(tmp_path):
    master = tmp_path / "master.sqlite"
    database(master)
    runner.bind_session(master, "key")
    with closing(sqlite3.connect(master)) as db, db:
        db.execute("UPDATE work_items SET job_id='z' WHERE job_id='a'")
    with pytest.raises(ValueError, match="incomplete mutation plan"):
        runner.pending_jobs(master, "key")


def test_unassigned_result_cannot_inflate_a_score(tmp_path):
    master = tmp_path / "master.sqlite"
    database(master, results=[("z", "NORMAL", "KILLED", "")])
    runner.bind_session(master, "key")
    with pytest.raises(ValueError, match="outside its mutation plan"):
        runner.pending_jobs(master, "key")


@pytest.mark.parametrize("change", [
    "UPDATE mutation_specs SET module_path='edid_wizard/outdated.py' WHERE job_id='b'",
    "DELETE FROM mutation_specs WHERE job_id='b'",
    "UPDATE work_items SET job_id='z' WHERE job_id='b'",
])
def test_worker_cannot_substitute_a_different_assignment(tmp_path, change):
    master = tmp_path / "master.sqlite"
    database(master, jobs=("a", "b", "c"))
    runner.bind_session(master, "key")
    batch = tmp_path / runner.DB_NAME
    database(batch, results=[("a", "NORMAL", "KILLED", ""), ("b", "NORMAL", "SURVIVED", "")])
    with closing(sqlite3.connect(batch)) as db, db:
        db.execute(change)
    with pytest.raises(RuntimeError, match="mutation plan|job IDs"):
        runner.merge(master, tmp_path, ["a", "b"], 0)
    assert batch.exists() and runner.pending_jobs(master, "key") == ["a", "b", "c"]


def test_matching_partial_batch_commits_only_assigned_work(tmp_path):
    master = tmp_path / "master.sqlite"
    database(master, jobs=("a", "b", "c"))
    runner.bind_session(master, "key")
    database(tmp_path / runner.DB_NAME, jobs=("c", "a"),
             results=[("a", "NORMAL", "KILLED", ""), ("c", "NORMAL", "SURVIVED", "")])
    runner.merge(master, tmp_path, ["c", "a"], 0)
    assert runner.pending_jobs(master, "key") == ["b"]


def test_content_and_package_layout_bind_the_session(tmp_path):
    config = tmp_path / "cosmic-ray.toml"
    for name in ("scripts", "fixtures", "examples", "edid_wizard", "tests"):
        (tmp_path / name).mkdir()
    (tmp_path / "fixtures/display.bin").write_bytes(bytes(128))
    (tmp_path / "scripts/check").write_bytes(b"true")
    for name in ("pyproject.toml", "cr_parallel.py", "governance_check.py", "PRINCIPLES.md", config.name):
        (tmp_path / name).touch()

    def key():
        return runner.fingerprint(tmp_path, config, "8.9")

    module = tmp_path / "edid_wizard/persist.py"
    module.write_bytes(b"z = 1")
    first = key()
    module.unlink()
    module = module.with_suffix("")
    module.mkdir()
    (module / "__init__.py").write_bytes(b"z = 1")
    second = key()
    (tmp_path / "tests/test_example.py").write_bytes(b"test")
    third = key()
    config.write_bytes(b"changed")
    fourth = key()
    plan = tmp_path / "examples/vertical-total.json"
    plan.write_bytes(b"[]")
    assert len({first, second, third, fourth, key()}) == 5
    target = tmp_path / "staging"
    runner.stage(tmp_path, config, target)
    assert (target / "examples" / plan.name).read_bytes() == plan.read_bytes()
    assert runner.fingerprint(target, target / config.name, "8.9") == key()


def test_mutation_settings_exclude_external_jobs():
    cosmic = tomllib.loads(runner.DEFAULT_CONFIG.read_text(encoding="utf-8"))["cosmic-ray"]
    mutmut = tomllib.loads((runner.PROJECT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mutmut"]
    assert cosmic["timeout"] >= 120 and cosmic["distributor"]["name"] == "local"
    for marker in ("e2e", "cross_distro", "release"):
        assert f"not {marker}" in cosmic["test-command"]
        assert f"not {marker}" in " ".join(mutmut["pytest_add_cli_args_test_selection"])
    assert {"examples", "fixtures", "scripts", "cr_parallel.py", "cosmic-ray.toml"} <= set(mutmut["also_copy"])


def test_cli_propagates_worker_error(monkeypatch, capsys):
    def fail(_args):
        raise RuntimeError("Worker exited with 7")

    monkeypatch.setattr(runner, "run", fail)
    assert runner.main(["--resume"]) == 1
    assert "Worker exited with 7" in capsys.readouterr().err
