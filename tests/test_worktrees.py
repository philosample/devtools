"""Worktree ownership and guarded cleanup regressions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from codex_devtools import worktrees
from codex_devtools.cli import main


def git(*args: str, cwd: Path) -> str:
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


class WorktreeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "source repo"
        self.repo.mkdir()
        git("init", "-b", "main", cwd=self.repo)
        git("config", "user.email", "test@example.invalid", cwd=self.repo)
        git("config", "user.name", "Test", cwd=self.repo)
        (self.repo / "README.md").write_text("fixture\n")
        (self.repo / ".gitignore").write_text("ignored.txt\n")
        git("add", "README.md", ".gitignore", cwd=self.repo)
        git("commit", "-m", "initial", cwd=self.repo)
        git("remote", "add", "origin", "git@github.com:example/repo.git", cwd=self.repo)
        self.worktree = self.root / "owned worktree"
        self.registry = self.root / "state" / "worktrees.json"
        env = patch.dict(
            os.environ, {"CODEX_DEVTOOLS_WORKTREE_REGISTRY": str(self.registry)}
        )
        env.start()
        self.addCleanup(env.stop)

    def start(self) -> dict:
        return worktrees.start(
            self.repo,
            self.worktree,
            "codex/fixture",
            "main",
            "chat-1",
            "STORY-1",
            "issue #1",
        )

    def test_start_update_release_and_audit(self) -> None:
        entry = self.start()
        self.assertEqual(entry["worktree"], str(self.worktree.resolve()))
        self.assertEqual(entry["branch"], "codex/fixture")
        self.assertFalse(entry["released"])
        updated = worktrees.update(
            self.worktree, "chat-1", pr="12", plan="issue #1 / PR #12"
        )
        self.assertEqual(updated["pr"], "12")
        self.assertTrue(worktrees.audit()[0]["clean"])
        self.assertTrue(worktrees.release(self.worktree, "chat-1")["released"])
        with self.assertRaisesRegex(ValueError, "released"):
            worktrees.update(self.worktree, "chat-1", pr="13")

    def test_register_normalizes_same_repository_pull_url(self) -> None:
        self.start()
        registered_worktree = self.root / "registered URL worktree"
        git(
            "worktree",
            "add",
            "-b",
            "codex/fixture-url",
            str(registered_worktree),
            "main",
            cwd=self.repo,
        )
        entry = worktrees.register(
            self.repo,
            registered_worktree,
            "chat-1",
            "STORY-1",
            "issue #1",
            pr="https://github.com/example/repo/pull/42",
        )
        self.assertEqual(entry["pr"], "42")

    def test_register_rejects_foreign_repository_pull_url(self) -> None:
        self.start()
        registered_worktree = self.root / "foreign URL worktree"
        git(
            "worktree",
            "add",
            "-b",
            "codex/fixture-foreign-url",
            str(registered_worktree),
            "main",
            cwd=self.repo,
        )
        with self.assertRaisesRegex(ValueError, "does not match worktree repository"):
            worktrees.register(
                self.repo,
                registered_worktree,
                "chat-1",
                "STORY-1",
                "issue #1",
                pr="https://github.com/elsewhere/repo/pull/42",
            )
        self.assertNotIn(
            str(registered_worktree.resolve()),
            json.loads(self.registry.read_text())["entries"],
        )

    def test_update_normalizes_pull_url_and_rejects_invalid_references(self) -> None:
        self.start()
        updated = worktrees.update(
            self.worktree,
            "chat-1",
            pr="https://github.com/example/repo/pull/42/",
        )
        self.assertEqual(updated["pr"], "42")
        invalid_references = (
            "https://github.com/elsewhere/repo/pull/42",
            "https://github.com.evil/example/repo/pull/42",
            "http://github.com/example/repo/pull/42",
            "https://github.com/example/repo/issues/42",
            "https://github.com/example/repo/pull/0",
            "https://github.com/example/repo/pull/42?tab=files",
            "https://[malformed/repo/pull/42",
            " https://github.com/example/repo/pull/42",
            "not-a-pr",
            "0",
        )
        for reference in invalid_references:
            with (
                self.subTest(reference=reference),
                self.assertRaisesRegex(
                    ValueError, "invalid GitHub PR reference|does not match"
                ),
            ):
                worktrees.update(self.worktree, "chat-1", pr=reference)
        self.assertEqual(worktrees.audit()[0]["pr"], "42")

    def test_wrong_owner_and_changed_head_refuse_release(self) -> None:
        self.start()
        worktrees.update(self.worktree, "chat-1", pr="12")
        with self.assertRaisesRegex(ValueError, "owner chat"):
            worktrees.release(self.worktree, "chat-2")
        (self.worktree / "new.txt").write_text("new\n")
        git("add", "new.txt", cwd=self.worktree)
        git("commit", "-m", "advance", cwd=self.worktree)
        with self.assertRaisesRegex(ValueError, "changed"):
            worktrees.release(self.worktree, "chat-1")
        worktrees.update(self.worktree, "chat-1")
        self.assertTrue(worktrees.release(self.worktree, "chat-1")["released"])

    def test_no_pr_read_only_worktree_can_be_released_but_not_cleaned_up(self) -> None:
        self.start()
        with self.assertRaisesRegex(ValueError, "owner chat"):
            worktrees.release(self.worktree, "chat-2")
        self.assertTrue(worktrees.release(self.worktree, "chat-1")["released"])
        with self.assertRaisesRegex(ValueError, "GitHub PR is required"):
            worktrees.cleanup(self.worktree, "chat-1")
        self.assertTrue(self.worktree.exists())

    def test_no_pr_release_rejects_untracked_changes(self) -> None:
        self.start()
        (self.worktree / "untracked.txt").write_text("keep\n")
        with self.assertRaisesRegex(ValueError, "must be clean"):
            worktrees.release(self.worktree, "chat-1")
        self.assertFalse(worktrees.audit()[0]["released"])

    def test_malformed_pr_cannot_bypass_clean_no_pr_release(self) -> None:
        self.start()
        with self.assertRaisesRegex(ValueError, "invalid GitHub PR reference"):
            worktrees.update(self.worktree, "chat-1", pr="not-a-pr")
        (self.worktree / "untracked.txt").write_text("keep\n")
        with self.assertRaisesRegex(ValueError, "must be clean"):
            worktrees.release(self.worktree, "chat-1")
        self.assertFalse(worktrees.audit()[0]["released"])

    def test_no_pr_release_rejects_changed_head(self) -> None:
        self.start()
        (self.worktree / "committed.txt").write_text("new\n")
        git("add", "committed.txt", cwd=self.worktree)
        git("commit", "-m", "advance", cwd=self.worktree)
        with self.assertRaisesRegex(ValueError, "changed"):
            worktrees.release(self.worktree, "chat-1")
        self.assertFalse(worktrees.audit()[0]["released"])

    def test_malformed_registry_is_preserved(self) -> None:
        self.registry.parent.mkdir()
        self.registry.write_text("{broken")
        original = self.registry.read_bytes()
        with self.assertRaisesRegex(ValueError, "invalid worktree registry"):
            worktrees.audit()
        self.assertEqual(self.registry.read_bytes(), original)

    def test_malformed_release_flag_cannot_enable_cleanup(self) -> None:
        self.start()
        data = json.loads(self.registry.read_text())
        data["entries"][str(self.worktree.resolve())]["released"] = "false"
        self.registry.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "invalid worktree registry entry"):
            worktrees.cleanup(self.worktree, "chat-1")
        self.assertTrue(self.worktree.exists())

    def test_blank_owner_cannot_enable_cleanup(self) -> None:
        self.start()
        data = json.loads(self.registry.read_text())
        data["entries"][str(self.worktree.resolve())]["owner_chat"] = ""
        data["entries"][str(self.worktree.resolve())]["released"] = True
        self.registry.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "invalid worktree registry entry"):
            worktrees.cleanup(self.worktree, "")
        self.assertTrue(self.worktree.exists())

    def test_start_preflights_registry_before_creating_worktree(self) -> None:
        self.registry.parent.mkdir()
        self.registry.write_text("{broken")
        with self.assertRaisesRegex(ValueError, "invalid worktree registry"):
            self.start()
        self.assertFalse(self.worktree.exists())
        self.assertEqual(git("branch", "--list", "codex/fixture", cwd=self.repo), "")

    def test_primary_checkout_cannot_be_registered(self) -> None:
        with self.assertRaisesRegex(ValueError, "primary repository checkout"):
            worktrees.register(self.repo, self.repo, "chat-1", "STORY-1", "issue #1")
        self.assertFalse(self.registry.exists())

    def test_cli_audit_returns_json(self) -> None:
        self.start()
        output = StringIO()
        with redirect_stdout(output):
            code = main(["worktree", "audit"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())[0]["story"], "STORY-1")

    def exclude(self, *patterns: str) -> None:
        exclude = self.repo / ".git" / "info" / "exclude"
        with exclude.open("a") as out:
            out.write("\n".join(patterns) + "\n")

    def age(self, worktree: Path, days: float = 10) -> None:
        old = time.time() - days * 86400
        paths = [worktree]
        for name in ("index", "HEAD", "logs/HEAD"):
            git_path = worktree / git("rev-parse", "--git-path", name, cwd=worktree)
            if name != "logs/HEAD" or git_path.exists():
                paths.append(git_path)
        for root, dirs, files in os.walk(worktree):
            paths.extend(Path(root, name) for name in (*dirs, *files))
        for path in paths:
            os.utime(path, (old, old), follow_symlinks=False)

    def fake_gh(self, merged=(), view=None, error=False, default="main"):
        """Mock gh; merged is a list of PR lists consumed in order (last repeats)."""
        real_run = worktrees._run
        responses = list(merged) or [[]]

        def run(*args: str, cwd=None, timeout=None) -> str:
            if args[0] != "gh":
                return real_run(*args, cwd=cwd)
            if error:
                raise ValueError("gh failed")
            if args[1:3] == ("pr", "list"):
                current = responses.pop(0) if len(responses) > 1 else responses[0]
                return json.dumps(current)
            if args[1:3] == ("repo", "view"):
                return json.dumps({"defaultBranchRef": {"name": default}})
            return json.dumps(view)

        return patch.object(worktrees, "_run", side_effect=run)

    def add_worktree(
        self, name: str, pr: str = "12", owner: str = "chat-1"
    ) -> tuple[Path, str]:
        path = self.root / name
        git("worktree", "add", "-b", f"codex/{name}", str(path), "main", cwd=self.repo)
        (path / f"{name}.txt").write_text(name)
        git("add", f"{name}.txt", cwd=path)
        git("commit", "-m", name, cwd=path)
        worktrees.register(self.repo, path, owner, "STORY-1", "issue #1", pr=pr)
        return path, git("rev-parse", "HEAD", cwd=path)

    def approve(self, *paths: Path) -> list[dict]:
        """Approved-list entries for worktrees, as a dry run reports them."""
        return [
            {
                "worktree": str(path.resolve()),
                "branch": git("branch", "--show-current", cwd=path),
                "head": git("rev-parse", "HEAD", cwd=path),
            }
            for path in paths
        ]

    def write_approved(self, content: object, name: str = "approved.json") -> Path:
        path = self.root / name
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def sweep_cli(self, *args: str) -> tuple[int, str, str]:
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(["worktree", "sweep", *args])
        return code, output.getvalue(), errors.getvalue()

    def prepare_release(self) -> dict:
        entry = self.start()
        worktrees.update(self.worktree, "chat-1", pr="12")
        worktrees.release(self.worktree, "chat-1")
        return entry

    def test_cleanup_deletes_ignored_caches_before_removal(self) -> None:
        self.exclude("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache")
        self.exclude(".DS_Store", "*.pyc", "notes.txt")
        entry = self.prepare_release()
        caches = [
            self.worktree / "__pycache__" / "m.pyc",
            self.worktree / ".pytest_cache" / "v" / "x",
            self.worktree / ".ruff_cache" / "y",
            self.worktree / ".mypy_cache" / "z",
            self.worktree / ".DS_Store",
            self.worktree / "pkg" / "__pycache__" / "a.pyc",
        ]
        for path in caches:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("cache")
        with self.fake_gh(view={"state": "MERGED", "headRefOid": entry["head"]}):
            (self.worktree / "notes.txt").write_text("keep")
            with self.assertRaisesRegex(ValueError, "changes"):
                worktrees.cleanup(self.worktree, "chat-1")
            self.assertTrue(all(path.exists() for path in caches))
            (self.worktree / "notes.txt").unlink()
            result = worktrees.cleanup(self.worktree, "chat-1")
        self.assertEqual(result["merged_pr"], "12")
        self.assertFalse(self.worktree.exists())

    def test_cleanup_refuses_symlink_named_like_cache(self) -> None:
        self.exclude("__pycache__", ".pytest_cache")
        entry = self.prepare_release()
        outside = self.root / "outside target"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep")
        os.symlink(outside, self.worktree / ".pytest_cache")
        with self.fake_gh(view={"state": "MERGED", "headRefOid": entry["head"]}):
            with self.assertRaisesRegex(ValueError, "changes"):
                worktrees.cleanup(self.worktree, "chat-1")
            (self.worktree / ".pytest_cache").unlink()
            (self.worktree / "__pycache__").mkdir()
            os.symlink(outside / "keep.txt", self.worktree / "__pycache__" / "link")
            with self.assertRaisesRegex(ValueError, "changes"):
                worktrees.cleanup(self.worktree, "chat-1")
        self.assertEqual((outside / "keep.txt").read_text(), "keep")
        self.assertTrue((self.worktree / "__pycache__" / "link").is_symlink())

    def test_finish_updates_releases_and_cleans_up_in_one_step(self) -> None:
        entry = self.start()
        with self.fake_gh(view={"state": "MERGED", "headRefOid": entry["head"]}):
            result = worktrees.finish(self.worktree, "chat-1", "12")
        self.assertEqual(result["merged_pr"], "12")
        self.assertFalse(self.worktree.exists())
        self.assertEqual(worktrees.audit(), [])

    def test_finish_refusal_leaves_registration_unchanged(self) -> None:
        self.start()
        original = self.registry.read_bytes()
        with self.fake_gh(view={"state": "OPEN", "headRefOid": "0" * 40}):
            with self.assertRaisesRegex(ValueError, "not merged"):
                worktrees.finish(self.worktree, "chat-1", "12")
            self.assertEqual(self.registry.read_bytes(), original)
            (self.worktree / "untracked.txt").write_text("keep")
            with self.assertRaisesRegex(ValueError, "changes"):
                worktrees.finish(self.worktree, "chat-1", "12")
        self.assertEqual(self.registry.read_bytes(), original)
        self.assertTrue(self.worktree.exists())

    def test_cli_finish_wrong_owner_names_next_step_without_owner_id(self) -> None:
        self.start()
        original = self.registry.read_bytes()
        errors = StringIO()
        with redirect_stderr(errors), redirect_stdout(StringIO()):
            code = main(
                [
                    "worktree",
                    "finish",
                    "--worktree",
                    str(self.worktree),
                    "--owner-chat",
                    "chat-2",
                    "--pr",
                    "12",
                ]
            )
        message = errors.getvalue()
        self.assertEqual(code, 2)
        self.assertIn("owner chat does not match registry", message)
        self.assertIn("ask the registered owner's session to finish it", message)
        self.assertNotIn("chat-1", message)
        self.assertNotIn("chat-2", message)
        self.assertEqual(self.registry.read_bytes(), original)

    def test_audit_does_not_rewrite_index(self) -> None:
        self.start()
        index = self.worktree / git(
            "rev-parse", "--git-path", "index", cwd=self.worktree
        )
        old = time.time() - 86400
        os.utime(index, (old, old))
        before = index.stat().st_mtime_ns
        os.utime(self.worktree / "README.md", None)  # stat-dirty, same content
        worktrees.audit()
        self.assertEqual(index.stat().st_mtime_ns, before)

    def test_sweep_dry_run_then_apply_removes_only_merged_idle_worktree(self) -> None:
        self.exclude("__pycache__", "*.pyc")
        merged, head = self.add_worktree("merged")
        (merged / "__pycache__").mkdir()
        (merged / "__pycache__" / "m.pyc").write_bytes(b"x")
        self.age(merged)
        registry_bytes = self.registry.read_bytes()
        pr_list = [{"number": 12, "headRefOid": head}]
        with self.fake_gh(merged=[pr_list]):
            dry = worktrees.sweep(apply=False, idle_days=3)
        self.assertEqual(dry["mode"], "dry-run")
        self.assertEqual(dry["removable"]["worktrees"], [str(merged.resolve())])
        self.assertEqual(dry["removable"]["entries"], self.approve(merged))
        self.assertTrue(merged.exists())
        self.assertEqual(self.registry.read_bytes(), registry_bytes)
        self.assertFalse(
            self.registry.with_name("worktree-restore-records.json").exists()
        )
        with self.fake_gh(merged=[pr_list]):
            applied = worktrees.sweep(
                apply=True, idle_days=3, approved=dry["removable"]["entries"]
            )
        self.assertEqual(applied["removed"]["count"], 1)
        self.assertFalse(merged.exists())
        self.assertNotIn("codex/merged", git("branch", "--list", cwd=self.repo))
        self.assertEqual(applied["branches_deleted"]["branches"], ["codex/merged"])
        self.assertEqual(json.loads(self.registry.read_text())["entries"], {})
        records = json.loads(
            self.registry.with_name("worktree-restore-records.json").read_text()
        )
        self.assertEqual(
            records,
            [
                {
                    "repository": str(self.repo.resolve()),
                    "path": str(merged.resolve()),
                    "branch": "codex/merged",
                    "head": head,
                    "owner": "chat-1",
                    "pr": "12",
                }
            ],
        )

    def test_sweep_keeps_unsafe_worktrees_with_reasons(self) -> None:
        self.exclude("__pycache__", "*.pyc")
        recent, recent_head = self.add_worktree("recent")
        unmerged, _ = self.add_worktree("unmerged", pr="13")
        no_pr, _ = self.add_worktree("nopr", pr="")
        dirty, dirty_head = self.add_worktree("dirty")
        (dirty / "new.txt").write_text("x")
        detached, _ = self.add_worktree("detached")
        git("checkout", "--detach", cwd=detached)
        linked, linked_head = self.add_worktree("linked")
        linker, _ = self.add_worktree("linker", pr="13")
        opened, opened_head = self.add_worktree("opened")
        unknown, unknown_head = self.add_worktree("unknown")
        ready, ready_head = self.add_worktree("ready")
        os.symlink(linked, linker / "link")
        for path in (unmerged, no_pr, dirty, detached, linked, linker, opened, unknown):
            self.age(path)
        self.age(ready)
        self.age(self.repo)
        merged = [
            {"number": 20, "headRefOid": head}
            for head in (
                dirty_head,
                linked_head,
                opened_head,
                unknown_head,
                recent_head,
                ready_head,
            )
        ]

        def open_files(path: Path):
            if path == opened.resolve():
                return ["cwd"]
            if path == unknown.resolve():
                return None
            return []

        with (
            self.fake_gh(merged=[merged]),
            patch.object(worktrees, "_open_files", side_effect=open_files),
        ):
            result = worktrees.sweep(apply=False, idle_days=3)
        kept = {reason: data["worktrees"] for reason, data in result["kept"].items()}
        expected = {
            "unmerged": unmerged,
            "no-PR": no_pr,
            "dirty": dirty,
            "detached": detached,
            "recently used": recent,
            "open files": opened,
            "open-files check unavailable": unknown,
            "link target": linked,
            "main checkout": self.repo,
        }
        for reason, path in expected.items():
            with self.subTest(reason=reason):
                self.assertIn(str(path.resolve()), kept[reason])
        self.assertEqual(result["removable"]["count"], 1)
        self.assertTrue(linker.exists())
        self.assertEqual(result["removable"]["worktrees"], [str(ready.resolve())])

        with (
            self.fake_gh(error=True),
            patch.object(worktrees, "_open_files", return_value=[]),
        ):
            failed = worktrees.sweep(apply=False, idle_days=3)
        self.assertEqual(failed["removable"]["count"], 0)
        self.assertIn(
            str(linked.resolve()), failed["kept"]["gh query failed"]["worktrees"]
        )

    def test_sweep_recheck_keeps_worktree_whose_head_moved(self) -> None:
        path, head = self.add_worktree("late")
        self.age(path)
        pr_list = [{"number": 12, "headRefOid": head}]
        moved: list[Path] = []

        def open_files(target: Path) -> list[str]:
            if not moved:  # the snapshot check runs first; the head moves after it
                moved.append(target)
                git("commit", "--allow-empty", "-m", "late", cwd=target)
            return []

        with (
            self.fake_gh(merged=[pr_list]),
            patch.object(worktrees, "_open_files", side_effect=open_files),
        ):
            result = worktrees.sweep(
                apply=True, idle_days=3, approved=self.approve(path)
            )
        self.assertEqual(result["removed"]["count"], 0)
        self.assertTrue(path.exists())
        self.assertEqual(result["skipped_at_recheck"]["unmerged"]["count"], 1)
        self.assertFalse(
            self.registry.with_name("worktree-restore-records.json").exists()
        )

    def test_sweep_computes_links_and_merged_heads_once_per_run(self) -> None:
        self.exclude("__pycache__", "*.pyc")
        first, first_head = self.add_worktree("first")
        second, second_head = self.add_worktree("second")
        self.age(first)
        self.age(second)
        pr_list = [
            {"number": 12, "headRefOid": first_head},
            {"number": 13, "headRefOid": second_head},
        ]
        with (
            patch.object(
                worktrees, "_link_targets", wraps=worktrees._link_targets
            ) as links,
            patch.object(
                worktrees, "_merged_heads", wraps=worktrees._merged_heads
            ) as merged,
            self.fake_gh(merged=[pr_list]),
            patch.object(worktrees, "_open_files", return_value=[]),
        ):
            result = worktrees.sweep(
                apply=True, idle_days=3, approved=self.approve(first, second)
            )
        self.assertEqual(result["removed"]["count"], 2)
        self.assertEqual(
            set(Counter(c.args[0] for c in links.call_args_list).values()), {1}
        )
        self.assertEqual(merged.call_count, 1)

    def test_merged_heads_query_uses_large_limit(self) -> None:
        calls: list[tuple[str, ...]] = []
        real_run = worktrees._run

        def run(*args: str, cwd=None) -> str:
            if args[0] == "gh":
                calls.append(args)
                return "[]"
            return real_run(*args, cwd=cwd)

        with patch.object(worktrees, "_run", side_effect=run):
            worktrees._merged_heads(self.repo)
        (listing,) = [call for call in calls if call[1:3] == ("pr", "list")]
        self.assertEqual(listing[listing.index("--limit") + 1], "20000")

    def test_sweep_removes_unregistered_linked_worktree_with_merged_head(self) -> None:
        self.add_worktree("registered")  # registers the repository; not merged
        loose = self.root / "loose"
        git("worktree", "add", "-b", "codex/loose", str(loose), "main", cwd=self.repo)
        (loose / "loose.txt").write_text("loose")
        git("add", "loose.txt", cwd=loose)
        git("commit", "-m", "loose", cwd=loose)
        loose_head = git("rev-parse", "HEAD", cwd=loose)
        self.age(loose)
        stray = self.root / "stray repo"
        stray.mkdir()
        git("init", "-b", "main", cwd=stray)
        git("config", "user.email", "test@example.invalid", cwd=stray)
        git("config", "user.name", "Test", cwd=stray)
        (stray / "s.txt").write_text("s")
        git("add", "s.txt", cwd=stray)
        git("commit", "-m", "stray", cwd=stray)
        stray_wt = self.root / "stray worktree"
        git("worktree", "add", "-b", "codex/stray", str(stray_wt), "main", cwd=stray)
        self.age(stray_wt)
        with (
            self.fake_gh(merged=[[{"number": 13, "headRefOid": loose_head}]]),
            patch.object(worktrees, "_open_files", return_value=[]),
        ):
            result = worktrees.sweep(
                apply=True, idle_days=3, approved=self.approve(loose)
            )
        self.assertEqual(result["removed"]["worktrees"], [str(loose.resolve())])
        self.assertFalse(loose.exists())
        self.assertTrue(stray_wt.exists())
        mentioned = json.dumps([result["kept"], result["removable"]])
        self.assertNotIn(str(stray_wt.resolve()), mentioned)
        records = json.loads(
            self.registry.with_name("worktree-restore-records.json").read_text()
        )
        self.assertEqual(records[-1]["path"], str(loose.resolve()))
        self.assertEqual(records[-1]["owner"], "")
        self.assertEqual(records[-1]["pr"], "13")

    def test_sweep_keeps_worktree_on_repository_default_branch(self) -> None:
        git("checkout", "-b", "develop", cwd=self.repo)
        default = self.root / "default branch worktree"
        git("worktree", "add", str(default), "main", cwd=self.repo)
        head = git("rev-parse", "HEAD", cwd=default)
        worktrees.register(self.repo, default, "chat-1", "STORY-1", "issue #1", pr="12")
        self.age(default)
        with (
            self.fake_gh(merged=[[{"number": 12, "headRefOid": head}]]),
            patch.object(worktrees, "_open_files", return_value=[]),
        ):
            result = worktrees.sweep(apply=False, idle_days=3)
        self.assertEqual(result["removable"]["count"], 0)
        self.assertIn(
            str(default.resolve()), result["kept"]["default branch"]["worktrees"]
        )

    def test_index_mtime_alone_is_not_recent_use(self) -> None:
        path, head = self.add_worktree("indexed")
        self.age(path)
        index = path / git("rev-parse", "--git-path", "index", cwd=path)
        os.utime(index, None)  # fresh index on an otherwise old worktree
        pr_list = [{"number": 12, "headRefOid": head}]
        with (
            self.fake_gh(merged=[pr_list]),
            patch.object(worktrees, "_open_files", return_value=[]),
        ):
            result = worktrees.sweep(apply=False, idle_days=3)
        self.assertIn(str(path.resolve()), result["removable"]["worktrees"])
        reflog = path / git("rev-parse", "--git-path", "logs/HEAD", cwd=path)
        self.assertTrue(reflog.exists())
        os.utime(reflog, None)  # fresh reflog counts as recent use
        with (
            self.fake_gh(merged=[pr_list]),
            patch.object(worktrees, "_open_files", return_value=[]),
        ):
            result = worktrees.sweep(apply=False, idle_days=3)
        self.assertIn(str(path.resolve()), result["kept"]["recently used"]["worktrees"])

    def test_cli_sweep_defaults_to_dry_run(self) -> None:
        output = StringIO()
        with self.fake_gh(merged=[[]]), redirect_stdout(output):
            code = main(["worktree", "sweep"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["mode"], "dry-run")

    def test_sweep_owner_scope_removes_only_that_owner_without_idle_wait(self) -> None:
        mine, mine_head = self.add_worktree("mine", pr="12")
        other, other_head = self.add_worktree("other", pr="13", owner="chat-2")
        pr_list = [
            {"number": 12, "headRefOid": mine_head},
            {"number": 13, "headRefOid": other_head},
        ]
        with self.fake_gh(merged=[pr_list]):
            dry = worktrees.sweep(apply=False, owners=["chat-1"])
        self.assertEqual(dry["idle_days"], 0)
        self.assertEqual(dry["removable"]["worktrees"], [str(mine.resolve())])
        with self.fake_gh(merged=[pr_list]):
            applied = worktrees.sweep(
                apply=True, owners=["chat-1"], approved=self.approve(mine)
            )
        self.assertEqual(applied["removed"]["worktrees"], [str(mine.resolve())])
        self.assertFalse(mine.exists())
        self.assertTrue(other.exists())

    def test_sweep_worktree_scope_keeps_unsafe_and_unnamed_worktrees(self) -> None:
        named, named_head = self.add_worktree("named", pr="12")
        dirty, dirty_head = self.add_worktree("dirty", pr="13")
        (dirty / "scratch.txt").write_text("uncommitted\n")
        pr_list = [
            {"number": 12, "headRefOid": named_head},
            {"number": 13, "headRefOid": dirty_head},
        ]
        with self.fake_gh(merged=[pr_list]):
            scoped = worktrees.sweep(apply=False, worktree_paths=[named])
        self.assertEqual(scoped["idle_days"], 0)
        self.assertEqual(scoped["removable"]["worktrees"], [str(named.resolve())])
        self.assertNotIn(
            str(dirty.resolve()), scoped["kept"].get("dirty", {}).get("worktrees", [])
        )
        with self.fake_gh(merged=[pr_list]):
            fresh = worktrees.sweep(apply=False)
        self.assertEqual(fresh["idle_days"], 3)
        self.assertEqual(fresh["removable"]["count"], 0)
        self.assertIn(str(named.resolve()), fresh["kept"]["recently used"]["worktrees"])

    def test_cli_sweep_owner_and_worktree_flags_set_scope(self) -> None:
        named, named_head = self.add_worktree("named", pr="12")
        pr_list = [{"number": 12, "headRefOid": named_head}]
        output = StringIO()
        with self.fake_gh(merged=[pr_list]), redirect_stdout(output):
            code = main(
                ["worktree", "sweep", "--owner", "chat-1", "--worktree", str(named)]
            )
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["idle_days"], 0)
        self.assertEqual(result["removable"]["worktrees"], [str(named.resolve())])

    def test_sweep_apply_requires_approved_list(self) -> None:
        merged, head = self.add_worktree("merged")
        self.age(merged)
        pr_list = [{"number": 12, "headRefOid": head}]
        with (
            self.fake_gh(merged=[pr_list]),
            self.assertRaisesRegex(ValueError, "requires an approved list"),
        ):
            worktrees.sweep(apply=True, idle_days=3)
        self.assertTrue(merged.exists())

    def test_cli_apply_without_approved_list_removes_nothing(self) -> None:
        merged, head = self.add_worktree("merged")
        self.age(merged)
        pr_list = [{"number": 12, "headRefOid": head}]
        with self.fake_gh(merged=[pr_list]):
            code, output, errors = self.sweep_cli("--apply")
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("--approved", errors)
        self.assertTrue(merged.exists())
        self.assertIn("codex/merged", git("branch", "--list", cwd=self.repo))
        self.assertFalse(
            self.registry.with_name("worktree-restore-records.json").exists()
        )

    def test_cli_apply_removes_only_listed_candidates(self) -> None:
        listed, listed_head = self.add_worktree("listed")
        unlisted, unlisted_head = self.add_worktree("unlisted", pr="13")
        self.age(listed)
        self.age(unlisted)
        pr_list = [
            {"number": 12, "headRefOid": listed_head},
            {"number": 13, "headRefOid": unlisted_head},
        ]
        approved = self.write_approved(self.approve(listed))
        with self.fake_gh(merged=[pr_list]):
            code, output, errors = self.sweep_cli(
                "--apply", "--approved", str(approved)
            )
        self.assertEqual((code, errors), (0, ""))
        result = json.loads(output)
        self.assertEqual(result["removed"]["worktrees"], [str(listed.resolve())])
        self.assertFalse(listed.exists())
        self.assertTrue(unlisted.exists())
        self.assertIn("codex/unlisted", git("branch", "--list", cwd=self.repo))
        self.assertEqual(result["branches_deleted"]["branches"], ["codex/listed"])
        self.assertEqual(
            result["approval"]["not_in_list"],
            {
                "reason": "candidate is not in the approved list",
                "count": 1,
                "worktrees": [str(unlisted.resolve())],
            },
        )

    def test_cli_apply_keeps_listed_worktree_whose_head_or_branch_changed(self) -> None:
        moved, old_head = self.add_worktree("moved")
        renamed, renamed_head = self.add_worktree("renamed")
        self.age(moved)
        self.age(renamed)
        approved = self.write_approved(self.approve(moved, renamed))
        git("commit", "--allow-empty", "-m", "later", cwd=moved)
        moved_head = git("rev-parse", "HEAD", cwd=moved)
        git("branch", "-m", "codex/renamed", "codex/renamed-2", cwd=renamed)
        self.age(moved)  # the commit and rename above must not count as recent use
        self.age(renamed)
        # both the old and the new head are merged, so only the approval differs
        pr_list = [
            {"number": 12, "headRefOid": old_head},
            {"number": 13, "headRefOid": moved_head},
            {"number": 14, "headRefOid": renamed_head},
        ]
        with self.fake_gh(merged=[pr_list]):
            code, output, _ = self.sweep_cli("--apply", "--approved", str(approved))
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertEqual(result["removed"]["count"], 0)
        self.assertTrue(moved.exists())
        self.assertTrue(renamed.exists())
        changed = result["approval"]["head_or_branch_changed"]
        self.assertEqual(changed["count"], 2)
        by_path = {entry["worktree"]: entry for entry in changed["entries"]}
        self.assertEqual(by_path[str(moved.resolve())]["approved_head"], old_head)
        self.assertEqual(by_path[str(moved.resolve())]["head"], moved_head)
        self.assertEqual(
            by_path[str(renamed.resolve())]["approved_branch"], "codex/renamed"
        )
        self.assertEqual(by_path[str(renamed.resolve())]["branch"], "codex/renamed-2")

    def test_cli_approved_entries_that_are_not_candidates_are_reported(self) -> None:
        listed, listed_head = self.add_worktree("listed")
        dirty, dirty_head = self.add_worktree("dirty")
        (dirty / "scratch.txt").write_text("uncommitted\n")
        self.age(listed)
        self.age(dirty)
        missing = self.root / "never created"
        entries = self.approve(listed, dirty)
        entries.append(
            {"worktree": str(missing), "branch": "codex/never", "head": "0" * 40}
        )
        approved = self.write_approved(entries)
        pr_list = [
            {"number": 12, "headRefOid": listed_head},
            {"number": 13, "headRefOid": dirty_head},
        ]
        with self.fake_gh(merged=[pr_list]):
            code, output, _ = self.sweep_cli("--apply", "--approved", str(approved))
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertEqual(result["removed"]["worktrees"], [str(listed.resolve())])
        self.assertTrue(dirty.exists())
        self.assertEqual(
            result["approval"]["not_candidate"]["entries"],
            [
                {"worktree": str(dirty.resolve()), "reason": "kept: dirty"},
                {
                    "worktree": str(missing.resolve(strict=False)),
                    "reason": "does not exist",
                },
            ],
        )

    def test_cli_malformed_approved_list_removes_nothing(self) -> None:
        merged, head = self.add_worktree("merged")
        self.age(merged)
        pr_list = [{"number": 12, "headRefOid": head}]
        (good,) = self.approve(merged)
        cases = {
            "not JSON": "{not json",
            "object instead of list": good,
            "non-object entry": ["merged"],
            "missing head": [{"worktree": good["worktree"], "branch": good["branch"]}],
            "extra key": [{**good, "repository": "elsewhere"}],
            "blank branch": [{**good, "branch": " "}],
            "relative worktree": [{**good, "worktree": "merged"}],
            "duplicate worktree": [good, dict(good)],
        }
        for name, content in cases.items():
            approved = self.write_approved(content, name="malformed.json")
            for mode in ([], ["--apply"]):
                with (
                    self.subTest(case=name, apply=bool(mode)),
                    self.fake_gh(merged=[pr_list]),
                ):
                    code, output, errors = self.sweep_cli(
                        *mode, "--approved", str(approved)
                    )
                    self.assertEqual((code, output), (2, ""))
                    self.assertIn("error:", errors)
                    self.assertTrue(merged.exists())
        missing = self.root / "absent.json"
        with self.fake_gh(merged=[pr_list]):
            code, output, errors = self.sweep_cli("--apply", "--approved", str(missing))
        self.assertEqual((code, output), (2, ""))
        self.assertIn("cannot read approved list", errors)
        self.assertTrue(merged.exists())
        self.assertIn("codex/merged", git("branch", "--list", cwd=self.repo))

    def test_cli_dry_run_ignores_valid_approved_list(self) -> None:
        merged, head = self.add_worktree("merged")
        self.age(merged)
        pr_list = [{"number": 12, "headRefOid": head}]
        approved = self.write_approved(self.approve(merged))
        with self.fake_gh(merged=[pr_list]):
            code, output, _ = self.sweep_cli("--approved", str(approved))
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertEqual(result["mode"], "dry-run")
        self.assertIsNone(result["approval"])
        self.assertTrue(merged.exists())

    def start_args(self, name: str, owner: str = "chat-1") -> list[str]:
        return [
            "worktree",
            "start",
            "--repository",
            str(self.repo),
            "--worktree",
            str(self.root / name),
            "--branch",
            f"codex/{name}",
            "--base",
            "main",
            "--owner-chat",
            owner,
            "--story",
            "STORY-2",
            "--plan",
            "issue #2",
        ]

    def test_start_reports_merged_owner_worktrees_on_stderr(self) -> None:
        _, merged_head = self.add_worktree("merged", pr="12")
        self.add_worktree("open", pr="14")
        _, other_head = self.add_worktree("theirs", pr="15", owner="chat-2")
        pr_list = [
            {"number": 12, "headRefOid": merged_head},
            {"number": 15, "headRefOid": other_head},
        ]
        output, errors = StringIO(), StringIO()
        with (
            self.fake_gh(merged=[pr_list]),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = main(self.start_args("next"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["owner_chat"], "chat-1")
        self.assertEqual(
            errors.getvalue(),
            "1 merged worktrees of this owner are not removed; review them with: "
            "python3 -m codex_devtools worktree sweep --owner chat-1\n",
        )

    def test_start_hint_is_silent_when_gh_fails_or_no_owner_worktrees(self) -> None:
        output, errors = StringIO(), StringIO()
        with self.fake_gh(error=True), redirect_stdout(output), redirect_stderr(errors):
            code = main(self.start_args("first"))
        self.assertEqual(code, 0)
        self.assertEqual(errors.getvalue(), "")
        self.add_worktree("merged", pr="12")
        errors = StringIO()
        with (
            self.fake_gh(error=True),
            redirect_stdout(StringIO()),
            redirect_stderr(errors),
        ):
            code = main(self.start_args("second"))
        self.assertEqual(code, 0)
        self.assertEqual(errors.getvalue(), "")

    def test_missing_worktree_audit_does_not_remove_record(self) -> None:
        self.start()
        git("worktree", "remove", str(self.worktree), cwd=self.repo)
        audit = worktrees.audit()
        self.assertFalse(audit[0]["present"])
        self.assertEqual(len(json.loads(self.registry.read_text())["entries"]), 1)

    def test_cleanup_requires_exact_merged_head_and_clean_tree(self) -> None:
        entry = self.start()
        worktrees.update(self.worktree, "chat-1", pr="12")
        with self.assertRaisesRegex(ValueError, "not released"):
            worktrees.cleanup(self.worktree, "chat-1")
        worktrees.release(self.worktree, "chat-1")
        real_run = worktrees._run

        def gh_result(*args: str, cwd=None) -> str:
            if args[0] == "gh":
                return json.dumps({"state": "MERGED", "headRefOid": entry["head"]})
            return real_run(*args, cwd=cwd)

        with patch.object(worktrees, "_run", side_effect=gh_result):
            (self.worktree / "untracked.txt").write_text("keep")
            with self.assertRaisesRegex(ValueError, "changes"):
                worktrees.cleanup(self.worktree, "chat-1")
            (self.worktree / "untracked.txt").unlink()
            (self.worktree / "ignored.txt").write_text("keep")
            with self.assertRaisesRegex(ValueError, "changes"):
                worktrees.cleanup(self.worktree, "chat-1")
            (self.worktree / "ignored.txt").unlink()
            with (
                patch.object(
                    worktrees,
                    "_run",
                    side_effect=lambda *args, cwd=None: (
                        json.dumps({"state": "MERGED", "headRefOid": "0" * 40})
                        if args[0] == "gh"
                        else real_run(*args, cwd=cwd)
                    ),
                ),
                self.assertRaisesRegex(ValueError, "exact worktree head"),
            ):
                worktrees.cleanup(self.worktree, "chat-1")
            result = worktrees.cleanup(self.worktree, "chat-1")
        self.assertEqual(result["merged_pr"], "12")
        self.assertFalse(self.worktree.exists())
        self.assertEqual(worktrees.audit(), [])
        self.assertNotIn("codex/fixture", git("branch", "--list", cwd=self.repo))

    def test_cleanup_accepts_legacy_same_repository_pull_url(self) -> None:
        entry = self.start()
        worktrees.update(self.worktree, "chat-1", pr="12")
        registry = json.loads(self.registry.read_text())
        registry["entries"][str(self.worktree.resolve())]["pr"] = (
            "https://github.com/example/repo/pull/12"
        )
        self.registry.write_text(json.dumps(registry))
        worktrees.release(self.worktree, "chat-1")
        real_run = worktrees._run
        commands = []

        def gh_result(*args: str, cwd=None) -> str:
            if args[0] == "gh":
                commands.append(args)
                return json.dumps({"state": "MERGED", "headRefOid": entry["head"]})
            return real_run(*args, cwd=cwd)

        with patch.object(worktrees, "_run", side_effect=gh_result):
            result = worktrees.cleanup(self.worktree, "chat-1")
        self.assertEqual(result["merged_pr"], "12")
        self.assertIn(
            (
                "gh",
                "pr",
                "view",
                "12",
                "--repo",
                "example/repo",
                "--json",
                "state,headRefOid",
            ),
            commands,
        )
        self.assertFalse(self.worktree.exists())

    def test_cleanup_rejects_legacy_foreign_repository_url(self) -> None:
        self.start()
        registry = json.loads(self.registry.read_text())
        record = registry["entries"][str(self.worktree.resolve())]
        record["pr"] = "https://github.com/elsewhere/repo/pull/12"
        record["released"] = True
        self.registry.write_text(json.dumps(registry))
        with self.assertRaisesRegex(ValueError, "does not match worktree repository"):
            worktrees.cleanup(self.worktree, "chat-1")
        self.assertTrue(self.worktree.exists())

    def test_sweep_keeps_branch_checked_out_in_another_worktree(self) -> None:
        merged, head = self.add_worktree("merged")
        other = self.root / "other checkout"
        # --force lets a second worktree check out a branch already in use.
        git("worktree", "add", "--force", str(other), "codex/merged", cwd=self.repo)
        self.age(merged)  # `other` stays fresh, so it is kept and never removed
        pr_list = [{"number": 12, "headRefOid": head}]
        with self.fake_gh(merged=[pr_list]):
            result = worktrees.sweep(
                apply=True, idle_days=3, approved=self.approve(merged)
            )
        self.assertEqual(result["removed"]["worktrees"], [str(merged.resolve())])
        self.assertFalse(merged.exists())
        self.assertTrue(other.exists())
        self.assertEqual(result["branches_deleted"]["count"], 0)
        self.assertEqual(
            result["branches_not_deleted"],
            {
                "checked out in another worktree": {
                    "count": 1,
                    "branches": ["codex/merged"],
                }
            },
        )
        self.assertEqual(
            git("rev-parse", "refs/heads/codex/merged", cwd=self.repo), head
        )

    def test_sweep_reports_branch_that_moved_before_deletion(self) -> None:
        merged, head = self.add_worktree("moved")
        self.age(merged)
        main_head = git("rev-parse", "main", cwd=self.repo)
        pr_list = [{"number": 12, "headRefOid": head}]
        real_recheck = worktrees._recheck_and_remove

        def move_after_removal(record, shared, idle_days):
            outcome = real_recheck(record, shared, idle_days)
            if outcome == "removed":  # the branch moves before its deletion
                git("update-ref", "refs/heads/codex/moved", main_head, cwd=self.repo)
            return outcome

        with (
            self.fake_gh(merged=[pr_list]),
            patch.object(
                worktrees, "_recheck_and_remove", side_effect=move_after_removal
            ),
        ):
            result = worktrees.sweep(
                apply=True, idle_days=3, approved=self.approve(merged)
            )
        self.assertEqual(result["removed"]["count"], 1)
        self.assertEqual(result["branches_deleted"]["count"], 0)
        kept = result["branches_not_deleted"]
        self.assertEqual(
            [name for data in kept.values() for name in data["branches"]],
            ["codex/moved"],
        )
        self.assertEqual(
            git("rev-parse", "refs/heads/codex/moved", cwd=self.repo), main_head
        )

    def test_open_files_output_without_file_names_is_unknown(self) -> None:
        # lsof printed a process line but no file name: not a trustworthy empty answer.
        for code in (0, 1):
            with self.subTest(exit_code=code):
                completed = subprocess.CompletedProcess(
                    ["lsof"], code, stdout="p4242\n", stderr=""
                )
                with patch.object(worktrees.subprocess, "run", return_value=completed):
                    self.assertIsNone(worktrees._open_files(self.root))

    def entries(self) -> dict:
        return json.loads(self.registry.read_text())["entries"]

    def test_prune_dry_run_then_apply_drops_entry_git_no_longer_lists(self) -> None:
        self.start()
        shutil.rmtree(self.worktree)
        git("worktree", "prune", cwd=self.repo)
        before = self.registry.read_text()
        dry = worktrees.prune()
        self.assertEqual(dry["mode"], "dry-run")
        self.assertEqual(dry["candidates"]["count"], 1)
        self.assertEqual(self.registry.read_text(), before)
        applied = worktrees.prune(apply=True)
        self.assertEqual(
            applied["removed"]["worktrees"], [str(self.worktree.resolve())]
        )
        self.assertEqual(self.entries(), {})
        # Branches are never touched by prune.
        self.assertIn("codex/fixture", git("branch", "--list", cwd=self.repo))

    def test_prune_keeps_entry_while_git_still_lists_deleted_directory(self) -> None:
        self.start()
        shutil.rmtree(self.worktree)
        result = worktrees.prune(apply=True)
        self.assertEqual(result["removed"]["count"], 0)
        self.assertEqual(
            result["kept"],
            {"git still lists worktree": [str(self.worktree.resolve())]},
        )
        self.assertEqual(len(self.entries()), 1)

    def test_prune_keeps_entry_whose_directory_exists(self) -> None:
        self.start()
        result = worktrees.prune(apply=True)
        self.assertEqual(result["removed"]["count"], 0)
        self.assertEqual(
            result["kept"], {"directory exists": [str(self.worktree.resolve())]}
        )
        self.assertEqual(len(self.entries()), 1)

    def test_prune_apply_keeps_entry_recreated_after_dry_run(self) -> None:
        self.start()
        shutil.rmtree(self.worktree)
        git("worktree", "prune", cwd=self.repo)
        self.assertEqual(worktrees.prune()["candidates"]["count"], 1)
        self.worktree.mkdir()
        result = worktrees.prune(apply=True)
        self.assertEqual(result["removed"]["count"], 0)
        self.assertEqual(
            result["kept"], {"directory exists": [str(self.worktree.resolve())]}
        )
        self.assertEqual(len(self.entries()), 1)

    def test_prune_keeps_entry_when_repository_is_missing(self) -> None:
        self.start()
        shutil.rmtree(self.worktree)
        shutil.rmtree(self.repo)
        result = worktrees.prune(apply=True)
        self.assertEqual(result["removed"]["count"], 0)
        self.assertEqual(
            result["kept"], {"repository missing": [str(self.worktree.resolve())]}
        )
        self.assertEqual(len(self.entries()), 1)

    def test_prune_keeps_entry_when_git_query_fails(self) -> None:
        self.start()
        shutil.rmtree(self.worktree)
        shutil.rmtree(self.repo / ".git")
        result = worktrees.prune(apply=True)
        self.assertEqual(result["removed"]["count"], 0)
        self.assertEqual(
            result["kept"], {"git query failed": [str(self.worktree.resolve())]}
        )
        self.assertIn(str(self.repo.resolve()), result["repository_errors"])
        self.assertEqual(len(self.entries()), 1)

    def test_cli_prune_defaults_to_dry_run_then_applies(self) -> None:
        self.start()
        shutil.rmtree(self.worktree)
        git("worktree", "prune", cwd=self.repo)
        output = StringIO()
        with redirect_stdout(output):
            code = main(["worktree", "prune"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["mode"], "dry-run")
        self.assertEqual(len(self.entries()), 1)
        output = StringIO()
        with redirect_stdout(output):
            code = main(["worktree", "prune", "--apply"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["removed"]["count"], 1)
        self.assertEqual(self.entries(), {})


if __name__ == "__main__":
    unittest.main()
