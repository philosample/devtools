"""Open-file detection and sweep removal against real processes and real git.

These tests never mock `_open_files` or `lsof`. They need `lsof` on PATH and
skip otherwise. The end-to-end sweep uses a fake `gh` script on PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_devtools import worktrees

SLEEP_SECONDS = 120
FAKE_GH = """#!/bin/sh
case "$1" in
  pr) printf '[{"number": 12, "headRefOid": "%s"}]' "$FAKE_GH_HEAD" ;;
  repo) printf '{"defaultBranchRef": {"name": "main"}}' ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""


def git(*args: str, cwd: Path) -> str:
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


@unittest.skipIf(shutil.which("lsof") is None, "lsof is not installed")
class OpenFilesTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.children: list[subprocess.Popen] = []
        self.addCleanup(self.stop_children)

    def stop_children(self) -> None:
        for child in self.children:
            child.kill()
            child.wait()

    def spawn(self, code: str, cwd: Path) -> None:
        child = subprocess.Popen(
            [sys.executable, "-c", code], cwd=cwd, stdin=subprocess.DEVNULL
        )
        self.children.append(child)
        time.sleep(0.2)  # let the child settle into its cwd or open file

    def test_child_with_cwd_in_subfolder_is_open(self) -> None:
        folder = self.root / "worktree"
        (folder / "sub").mkdir(parents=True)
        self.spawn(f"import time; time.sleep({SLEEP_SECONDS})", folder / "sub")
        found = worktrees._open_files(folder)
        self.assertTrue(found, "a process with cwd in a subfolder must be seen")

    def test_child_holding_file_open_is_open(self) -> None:
        folder = self.root / "worktree"
        folder.mkdir()
        code = (
            "import time\n"
            f"handle = open({str(folder / 'held.txt')!r}, 'w')\n"
            f"time.sleep({SLEEP_SECONDS})\n"
        )
        self.spawn(code, folder)
        found = worktrees._open_files(folder)
        self.assertTrue(found, "a file held open by another process must be seen")
        self.assertTrue(any(name.endswith("held.txt") for name in found or []), found)

    def test_unused_folder_has_no_open_files(self) -> None:
        folder = self.root / "idle"
        (folder / "nested").mkdir(parents=True)
        (folder / "nested" / "file.txt").write_text("unused")
        self.assertEqual(worktrees._open_files(folder), [])

    def test_sweep_own_cwd_does_not_count(self) -> None:
        folder = self.root / "inside"
        folder.mkdir()
        previous = os.getcwd()
        os.chdir(folder)
        try:
            self.assertEqual(worktrees._open_files(folder), [])
        finally:
            os.chdir(previous)

    def test_symlinked_temp_path_still_matches(self) -> None:
        # On macOS the temp root is a symlink: /var -> /private/var.
        real = self.root / "real"
        (real / "sub").mkdir(parents=True)
        link = self.root / "link"
        link.symlink_to(real, target_is_directory=True)
        self.spawn(f"import time; time.sleep({SLEEP_SECONDS})", real / "sub")
        found = worktrees._open_files(link)
        self.assertTrue(found, "a symlinked folder path must still see its files")

    def test_lsof_error_keeps_worktree(self) -> None:
        # lsof rejects a missing path with a warning on stderr: unknown, not empty.
        self.assertIsNone(worktrees._open_files(self.root / "missing"))

    def test_missing_lsof_keeps_worktree(self) -> None:
        folder = self.root / "idle"
        folder.mkdir()
        with patch.dict(os.environ, {"PATH": str(self.root)}):
            self.assertIsNone(worktrees._open_files(folder))


@unittest.skipIf(shutil.which("lsof") is None, "lsof is not installed")
class SweepRealProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source repo"
        self.repo.mkdir()
        git("init", "-b", "main", cwd=self.repo)
        git("config", "user.email", "test@example.invalid", cwd=self.repo)
        git("config", "user.name", "Test", cwd=self.repo)
        (self.repo / "README.md").write_text("fixture\n")
        git("add", "README.md", cwd=self.repo)
        git("commit", "-m", "initial", cwd=self.repo)
        git("remote", "add", "origin", "git@github.com:example/repo.git", cwd=self.repo)
        self.registry = self.root / "state" / "worktrees.json"
        env = patch.dict(
            os.environ, {"CODEX_DEVTOOLS_WORKTREE_REGISTRY": str(self.registry)}
        )
        env.start()
        self.addCleanup(env.stop)

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        path = patch.dict(
            os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        )
        path.start()
        self.addCleanup(path.stop)

    def test_child_in_merged_clean_worktree_blocks_sweep_until_it_exits(self) -> None:
        worktree = self.root / "merged"
        git(
            "worktree",
            "add",
            "-b",
            "codex/merged",
            str(worktree),
            "main",
            cwd=self.repo,
        )
        (worktree / "merged.txt").write_text("merged")
        git("add", "merged.txt", cwd=worktree)
        git("commit", "-m", "merged", cwd=worktree)
        head = git("rev-parse", "HEAD", cwd=worktree)
        worktrees.register(
            self.repo, worktree, "chat-1", "STORY-1", "issue #1", pr="12"
        )
        real_worktree = worktree.resolve()
        child = subprocess.Popen(
            [sys.executable, "-c", f"import time; time.sleep({SLEEP_SECONDS})"],
            cwd=worktree,
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (child.kill(), child.wait()))
        time.sleep(0.2)
        os.environ["FAKE_GH_HEAD"] = head
        self.addCleanup(os.environ.pop, "FAKE_GH_HEAD", None)

        approved = [
            {"worktree": str(real_worktree), "branch": "codex/merged", "head": head}
        ]
        kept = worktrees.sweep(apply=True, idle_days=0, approved=approved)
        self.assertEqual(kept["removed"]["count"], 0)
        self.assertEqual(kept["kept"]["open files"]["worktrees"], [str(real_worktree)])
        self.assertTrue(worktree.exists())
        self.assertIn("codex/merged", git("branch", "--list", cwd=self.repo))

        child.kill()
        child.wait()
        applied = worktrees.sweep(apply=True, idle_days=0, approved=approved)
        self.assertEqual(applied["removed"]["worktrees"], [str(real_worktree)])
        self.assertFalse(worktree.exists())
        self.assertEqual(json.loads(self.registry.read_text())["entries"], {})
        self.assertNotIn("codex/merged", git("branch", "--list", cwd=self.repo))
        self.assertEqual(applied["branches_deleted"]["branches"], ["codex/merged"])
        self.assertEqual(applied["branches_not_deleted"], {})

    def test_moved_branch_and_default_branch_are_kept(self) -> None:
        recorded = git("rev-parse", "main", cwd=self.repo)
        git("branch", "codex/moved", "main", cwd=self.repo)
        moved = git(
            "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "moved", cwd=self.repo
        )
        git("update-ref", "refs/heads/codex/moved", moved, cwd=self.repo)
        status = worktrees._delete_branch(
            str(self.repo), {"branch": "codex/moved", "head": recorded}, "main"
        )
        self.assertTrue(status.startswith("not deleted"), status)
        self.assertIn("codex/moved", git("branch", "--list", cwd=self.repo))
        status = worktrees._delete_branch(
            str(self.repo), {"branch": "main", "head": recorded}, "main"
        )
        self.assertEqual(status, "default branch")
        self.assertIn("main", git("branch", "--list", cwd=self.repo))
