#!/usr/bin/env python3
"""Run Cosmic Ray in isolated copies and checkpoint verified batches.

Create a session with --init, run without arguments or with --resume, and
inspect it with --status. Each session represents one set of source files,
tests, mutation configuration and Cosmic Ray version.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
DEFAULT_SESSION = PROJECT / ".tmp" / "mutations.sqlite"
DEFAULT_CONFIG = PROJECT / "cosmic-ray.toml"
BATCH = 128
DB_NAME = "batch.sqlite"
IGNORED = {"__pycache__", "_artifacts", "_screenshots", ".pytest_cache", ".hypothesis"}


def inputs(root: Path, config: Path) -> dict[Path, Path]:
    result = {Path("cosmic-ray.toml"): config}
    for name in ("pyproject.toml", "cr_parallel.py", "governance_check.py", "PRINCIPLES.md"):
        result[Path(name)] = root / name
    for name in ("edid_wizard", "tests", "scripts", "fixtures", "examples"):
        directory = root / name
        if not directory.is_dir():
            raise FileNotFoundError(directory)
        for path in directory.rglob("*"):
            rel = path.relative_to(root)
            if path.is_file() and not IGNORED.intersection(rel.parts) and path.suffix != ".pyc":
                result[rel] = path
    return result


def fingerprint(root: Path, config: Path, version: str) -> str:
    digest = hashlib.sha256(f"{version} {sys.version_info[:2]}".encode())
    for name, path in sorted(inputs(root, config).items()):
        digest.update(name.as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def stage(root: Path, config: Path, target: Path) -> None:
    target.mkdir()
    for name, path in inputs(root, config).items():
        out = target / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)


def plan_hash(db: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    count = 0
    for row in db.execute("SELECT m.* FROM mutation_specs AS m JOIN work_items USING (job_id) ORDER BY m.job_id"):
        digest.update(json.dumps(row, separators=(",", ":")).encode() + b"\n")
        count += 1
    # Both tables use job_id as their primary key. The join must cover every row in both.
    sizes = db.execute("SELECT (SELECT count(*) FROM mutation_specs), (SELECT count(*) FROM work_items)").fetchone()
    if not count or sizes != (count, count):
        raise ValueError("Empty or incomplete mutation plan")
    return digest.hexdigest()


def bind_session(session: Path, key: str) -> None:
    with closing(sqlite3.connect(session)) as db, db:
        for (name,) in db.execute("SELECT DISTINCT module_path FROM mutation_specs"):
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or path.parts[:1] != ("edid_wizard",):
                raise ValueError(f"Unsafe mutation target {name!r}. Use a project-relative edid_wizard path.")
        plan = plan_hash(db)
        db.execute("CREATE TABLE edid_wizard_inputs (source TEXT, plan TEXT)")
        db.execute("INSERT INTO edid_wizard_inputs VALUES (?, ?)", (key, plan))


def pending_jobs(session: Path, key: str) -> list[str]:
    if not session.is_file():
        raise ValueError(f"Missing {session}. Run with --init first.")
    with closing(sqlite3.connect(session.as_uri() + "?mode=ro", uri=True)) as db:
        try:
            bound = db.execute("SELECT source, plan FROM edid_wizard_inputs").fetchone()
        except sqlite3.Error as e:
            raise ValueError("Unbound session. Use --init with a new --session path.") from e
        if bound != (key, plan_hash(db)):
            raise ValueError("Changed source, tests, config or mutation plan. Use --init with a new --session path.")
        orphan = db.execute("SELECT job_id FROM work_results EXCEPT SELECT job_id FROM work_items LIMIT 1").fetchone()
        if orphan is not None:
            raise ValueError("The session contains results outside its mutation plan. Use a fresh session.")
        jobs = [r[0] for r in db.execute("SELECT job_id FROM work_items EXCEPT SELECT job_id FROM work_results")]
        counts = dict(db.execute("SELECT test_outcome, count(*) FROM work_results GROUP BY test_outcome"))
        failed = db.execute(
            "SELECT count(*) FROM work_results WHERE worker_outcome IS NOT 'NORMAL' OR "
            "test_outcome IS NULL OR test_outcome NOT IN ('KILLED','SURVIVED') OR output='timeout'"
        ).fetchone()[0]
        print(f"{session}  Pending {len(jobs)}  Results {counts}  Worker failures or timeouts {failed}")
        if failed:
            raise ValueError("The session contains invalid test outcomes. Use a fresh session.")
        return jobs


def new_batch(session: Path, work: Path, jobs: list[str]) -> None:
    from cosmic_ray.work_db import WorkDB

    batch = work / DB_NAME
    WorkDB(str(batch), WorkDB.Mode.create).close()
    with closing(sqlite3.connect(batch)) as db, db:
        db.execute("ATTACH DATABASE ? AS source", (str(session),))
        db.executemany("INSERT INTO work_items VALUES (?)", ((job,) for job in jobs))
        db.execute(
            "INSERT INTO mutation_specs SELECT * FROM source.mutation_specs "
            "WHERE job_id IN (SELECT job_id FROM main.work_items)"
        )


def merge(session: Path, work: Path, jobs: list[str], code: int) -> None:
    """Commit a complete worker result set only. Keep its log and database on all errors."""
    if code != 0:
        raise RuntimeError(f"Worker exited with {code}. See {work / 'exec.log'}")
    with closing(sqlite3.connect(session)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS batch", (str(work / DB_NAME),))
        db.execute("BEGIN")
        assigned = {row[0] for row in db.execute("SELECT job_id FROM batch.work_items")}
        if not jobs or assigned != set(jobs) or len(assigned) != len(jobs):
            raise RuntimeError(f"Unexpected worker job IDs in {work}")
        expected = db.execute(
            "SELECT * FROM main.mutation_specs WHERE job_id IN (SELECT job_id FROM batch.work_items) ORDER BY job_id"
        ).fetchall()
        actual = db.execute("SELECT * FROM batch.mutation_specs ORDER BY job_id").fetchall()
        if len(expected) != len(jobs) or actual != expected:
            raise RuntimeError(f"Worker mutation plan differs from its assignment in {work}")
        results = db.execute("SELECT job_id, worker_outcome, test_outcome, output='timeout' FROM batch.work_results")
        seen = set()
        for job, worker, outcome, timeout in results:
            if worker != "NORMAL" or outcome not in {"SURVIVED", "KILLED"} or timeout:
                raise RuntimeError(f"Invalid result for {job} ({worker}, {outcome}, timeout={timeout}). See {work}")
            seen.add(job)
        if seen != assigned:
            raise RuntimeError(f"Unexpected or incomplete worker results in {work}")
        db.execute("INSERT INTO main.work_results SELECT * FROM batch.work_results")


def launch(work: Path, action: str) -> subprocess.Popen[bytes]:
    command = [sys.executable, "-m", "cosmic_ray.cli", action, "cosmic-ray.toml"]
    if action == "baseline":
        command.extend(["--session-file", "baseline.sqlite"])
    else:
        command.append(DB_NAME)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(work), *(p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p).resolve() != PROJECT)]
    )
    env.pop("EDID_WIZARD_CROSS_DISTRO", None)
    env.pop("PYTEST_ADDOPTS", None)
    with (work / f"{action}.log").open("wb") as log:
        return subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)


def baseline(work: Path) -> None:
    if launch(work, "baseline").wait():
        raise RuntimeError(f"Baseline failed. See {work / 'baseline.log'}")
    with closing(sqlite3.connect(work / "baseline.sqlite")) as db:
        rows = db.execute("SELECT worker_outcome, test_outcome FROM work_results").fetchall()
    if rows != [("NORMAL", "SURVIVED")]:
        raise RuntimeError(f"No clean baseline. See {work / 'baseline.sqlite'}")


def initialize(work: Path, session: Path, key: str) -> None:
    if launch(work, "init").wait():
        raise RuntimeError(f"Initialization failed. See {work / 'init.log'}")
    fresh = work / DB_NAME
    bind_session(fresh, key)
    with fresh.open("rb") as source, session.open("xb") as target:
        shutil.copyfileobj(source, target)


def run_batches(args: argparse.Namespace, source: Path, jobs: list[str]) -> None:
    size = min(BATCH, math.ceil(len(jobs) / args.shards))
    active = []
    try:
        for offset in range(0, len(jobs), size):
            if active and args.stagger:
                time.sleep(args.stagger)
            batch = jobs[offset : offset + size]
            work = source.parent / f"worker-{offset}"
            stage(source, source / "cosmic-ray.toml", work)
            new_batch(args.session, work, batch)
            active.append((work, batch, launch(work, "exec")))
            if len(active) == args.max_concurrent or offset + size >= len(jobs):
                for folder, planned, proc in active:
                    merge(args.session, folder, planned, proc.wait())
                    if not args.no_cleanup:
                        shutil.rmtree(folder)
                active.clear()
                print(f"Checkpointed {offset + len(batch)} / {len(jobs)} jobs", flush=True)
    finally:
        for _, _, proc in active:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()


def run(args: argparse.Namespace) -> None:
    version = importlib.metadata.version("cosmic-ray")
    key = fingerprint(PROJECT, args.config, version)
    session = args.session.resolve()
    args.session = session
    if args.init and session.exists():
        raise ValueError("Session already exists. Supply a new --session path.")
    jobs: list[str] = []
    if not (args.init or args.baseline):
        jobs = pending_jobs(session, key)
        if args.status or not jobs:
            return
    session.parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="mutation-", dir=session.parent))
    source = root / "source"
    print(f"Working in {root}", flush=True)
    stage(PROJECT, args.config, source)
    if fingerprint(source, source / "cosmic-ray.toml", version) != key:
        raise ValueError("Source changed during staging")
    baseline(source)
    if args.init:
        initialize(source, session, key)
        pending_jobs(session, key)
    elif not args.baseline:
        run_batches(args, source, jobs)
        if pending_jobs(session, key):
            raise RuntimeError("Jobs remain after execution")
    if fingerprint(PROJECT, args.config, version) != key:
        raise ValueError("Source changed during execution. Results apply only to the earlier tree.")
    if not args.no_cleanup:
        shutil.rmtree(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    for action in ("init", "status", "baseline", "resume"):
        actions.add_argument("--" + action, action="store_true")
    parser.add_argument("--session", type=Path, default=DEFAULT_SESSION)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--shards", type=int, default=1, help="Minimum number of batches")
    parser.add_argument("--max-concurrent", type=int, default=1, choices=range(1, 5))
    parser.add_argument("--stagger", type=float, default=0.0)
    parser.add_argument("--no-cleanup", action="store_true", help="Also retain successful workers")
    args = parser.parse_args(argv)
    if args.shards < 1 or args.stagger < 0 or not math.isfinite(args.stagger):
        parser.error("Expected a positive shard count and a finite nonnegative stagger")
    try:
        run(args)
    except importlib.metadata.PackageNotFoundError:
        print("Install the dev extra for Cosmic Ray.", file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"Mutation run failed. {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Resume the same session with --resume.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
