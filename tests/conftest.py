from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from noredo import _signing, _store

SRC = str(Path(__file__).resolve().parents[1] / "src")


def environment_without_coverage() -> dict[str, str]:
    inherited = {name: value for name, value in os.environ.items() if not name.startswith("COVERAGE_")}
    return {**inherited, "PYTHONPATH": SRC}


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("NOREDO_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOREDO_KEY", "tests")
    monkeypatch.delenv("NOREDO_DISABLE", raising=False)
    _signing.reset_for_tests()
    yield
    _store.close_all()
    _signing.reset_for_tests()


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, name: str, code: str) -> None:
        path = self.root / name
        path.write_text(textwrap.dedent(code).lstrip(), encoding="utf-8")
        for pyc in (self.root / "__pycache__").glob(f"{path.stem}.*.pyc"):
            pyc.unlink()

    def environment(self) -> dict[str, str]:
        return {**os.environ, "PYTHONPATH": SRC, "PYTHONDONTWRITEBYTECODE": "1"}

    def run(
        self,
        script: str = "main.py",
        *,
        check: bool = True,
        env: dict[str, str | None] | None = None,
        cwd: Path | None = None,
        args: tuple[str, ...] = (),
    ):
        full_env = self.environment()
        for name, value in (env or {}).items():
            if value is None:
                full_env.pop(name, None)
            else:
                full_env[name] = value
        proc = subprocess.run(
            [sys.executable, str(self.root / script), *args],
            cwd=cwd or self.root,
            capture_output=True,
            text=True,
            env=full_env,
            timeout=120,
        )
        if check and proc.returncode != 0:
            raise AssertionError(f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    return Project(root)
