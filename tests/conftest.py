from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from noredo import _store

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("NOREDO_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("NOREDO_DISABLE", raising=False)
    yield
    _store.close_all()


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, name: str, code: str) -> None:
        path = self.root / name
        path.write_text(textwrap.dedent(code).lstrip(), encoding="utf-8")
        for pyc in (self.root / "__pycache__").glob(f"{path.stem}.*.pyc"):
            pyc.unlink()

    def run(self, script: str = "main.py", *, check: bool = True, env: dict[str, str] | None = None):
        full_env = {**os.environ, "PYTHONPATH": SRC, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})}
        proc = subprocess.run(
            [sys.executable, script], cwd=self.root, capture_output=True, text=True, env=full_env, timeout=60
        )
        if check and proc.returncode != 0:
            raise AssertionError(f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    return Project(root)
