from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "find-test-python.sh"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(cwd)},
    )


def _write_python(path: Path, *, pytest: bool) -> None:
    """Fake interpreter: answers `-c 'import pytest'` according to `pytest`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    status = 0 if pytest else 1
    path.write_text(
        f'#!/bin/sh\nif [ "$1" = "-c" ]; then\n  exit {status}\nfi\nexit 9\n'
    )
    path.chmod(0o755)


class FindTestPythonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.main = base / "main"
        self.worktree = base / "worktrees" / "shared-venv"
        self.home = base / "home"
        self.main.mkdir()
        self.home.mkdir()
        _git(self.main, "init", "-q")
        _git(self.main, "config", "user.name", "Test")
        _git(self.main, "config", "user.email", "test@example.invalid")
        (self.main / "README").write_text("fixture\n")
        _git(self.main, "add", "README")
        _git(self.main, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
        _git(
            self.main,
            "worktree",
            "add",
            "-q",
            "-b",
            "fixture-branch",
            str(self.worktree),
        )

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, cwd: Path | None = None, pipx_home: Path | None = None):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.home)}
        if pipx_home is not None:
            env["PIPX_HOME"] = str(pipx_home)
        return subprocess.run(
            ["sh", str(SCRIPT)],
            cwd=cwd or self.worktree,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def assertChosen(self, result, expected: Path):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            Path(result.stdout.strip()).resolve(),
            expected.resolve(),
            result.stderr,
        )

    def test_linked_worktree_uses_main_checkout_venv_before_anything_else(self):
        main_python = self.main / ".venv" / "bin" / "python"
        _write_python(main_python, pytest=True)
        _write_python(self.worktree / ".venv" / "bin" / "python", pytest=True)
        pipx = self.home / ".local/pipx/venvs/pytest/bin/python"
        _write_python(pipx, pytest=True)

        self.assertChosen(self.run_script(), main_python)

    def test_worktree_local_venv_is_never_used(self):
        _write_python(self.worktree / ".venv" / "bin" / "python", pytest=True)

        result = self.run_script()

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("no Python with pytest", result.stderr)

    def test_main_venv_without_pytest_falls_back_to_pipx_home(self):
        _write_python(self.main / ".venv" / "bin" / "python", pytest=False)
        pipx_home = self.home / "custom-pipx"
        pipx_python = pipx_home / "venvs/pytest/bin/python"
        _write_python(pipx_python, pytest=True)

        self.assertChosen(self.run_script(pipx_home=pipx_home), pipx_python)

    def test_default_pipx_locations_are_used_without_pipx_home(self):
        for relative in (
            ".local/pipx/venvs/pytest/bin/python",
            "Library/Application Support/pipx/venvs/pytest/bin/python",
        ):
            with self.subTest(location=relative):
                python = self.home / relative
                _write_python(python, pytest=True)
                self.assertChosen(self.run_script(), python)
                python.unlink()

    def test_pipx_home_overrides_default_locations(self):
        _write_python(self.home / ".local/pipx/venvs/pytest/bin/python", pytest=True)
        result = self.run_script(pipx_home=self.home / "empty-pipx")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_plain_checkout_uses_its_own_venv_as_in_ci(self):
        main_python = self.main / ".venv" / "bin" / "python"
        _write_python(main_python, pytest=True)

        self.assertChosen(self.run_script(cwd=self.main), main_python)

    def test_missing_python_fails_clearly_and_creates_no_venv(self):
        result = self.run_script()

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("no Python with pytest", result.stderr)
        self.assertIn(str(self.main.resolve()), result.stderr)
        self.assertFalse((self.main / ".venv").exists())
        self.assertFalse((self.worktree / ".venv").exists())


if __name__ == "__main__":
    unittest.main()
