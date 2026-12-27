"""Build only from the release inputs in a temporary copy."""

from __future__ import annotations

import shutil
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def stage_sources(path: Path) -> None:
    path.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "_screenshots", "_artifacts", "*.pyc", ".pytest_cache")
    for name in ("edid_wizard", "tests", "examples", "scripts", "fixtures", "standards"):
        shutil.copytree(PROJECT / name, path / name, ignore=ignore)
    for optional in ("packaging", ".github"):
        if (PROJECT / optional).is_dir():
            shutil.copytree(PROJECT / optional, path / optional, ignore=ignore)
    for item in PROJECT.iterdir():
        if item.is_file() and (item.name == "LICENSE" or item.suffix in {".in", ".md", ".py", ".txt", ".toml"}):
            shutil.copyfile(item, path / item.name)
