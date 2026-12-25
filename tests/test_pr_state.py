"""Offline tests for `pr state` with a fake gh on the subprocess boundary."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

from codex_devtools.cli import main

HEAD = "a" * 40
OTHER_HEAD = "c" * 40
BASE = "b" * 40
REPO = "philosample/devtools"
CHECK_STATES = {
    "pass": "SUCCESS",
    "fail": "FAILURE",
    "pending": "PENDING",
    "skipping": "SKIPPED",
    "cancel": "CANCELLED",
}


def ok(payload) -> tuple[int, str, str]:
    return (0, json.dumps(payload), "")


def view(number, *, state="OPEN", draft=False, mergeable="MERGEABLE", head=HEAD):
    return ok(
        {
            "number": number,
            "state": state,
            "isDraft": draft,
            "headRefOid": head,
            "mergeable": mergeable,
        }
    )


def check(name, bucket):
    return {
        "name": name,
        "bucket": bucket,
        "state": CHECK_STATES[bucket],
        "workflow": "CI",
        "link": "",
        "startedAt": "",
        "completedAt": "",
    }


def thread_page(nodes, *, number=178, has_next=False, cursor=None, head=HEAD):
    return ok(
        {
            "data": {
                "repository": {
                    "pullRequest": {
                        "id": f"PR_{number}",
                        "headRefOid": head,
                        "baseRefOid": BASE,
                        "state": "OPEN",
                        "reviewThreads": {
                            "nodes": [
                                {"id": node_id, "isResolved": resolved}
                                for node_id, resolved in nodes
                            ],
                            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                        },
                    }
                }
            }
        }
    )


class FakeGH:
    """Routes the four gh invocations that `pr state` makes."""

    def __init__(self):
        self.views: dict[int, tuple] = {}
        self.checks: dict[int, tuple] = {}
        self.threads: dict[int, list[tuple]] = {}
        self.repo_view: tuple | None = None
        self.calls: list[list[str]] = []

    def __call__(self, argv, **_kwargs):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:3] == ["gh", "repo", "view"]:
            spec = self.repo_view or ok({"nameWithOwner": REPO})
        elif argv[:3] == ["gh", "pr", "view"]:
            spec = self.views[int(argv[3])]
        elif argv[:3] == ["gh", "pr", "checks"]:
            spec = self.checks[int(argv[3])]
        elif argv[:3] == ["gh", "api", "graphql"]:
            number = int(
                next(a.split("=", 1)[1] for a in argv if a.startswith("number="))
            )
            pages = self.threads[number]
            paged = any(a.startswith("after=") for a in argv)
            spec = pages[1] if paged else pages[0]
        else:
            raise AssertionError(f"unexpected gh call: {argv}")
        returncode, stdout, stderr = spec
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


class PRStateTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeGH()
        for number in (178, 179):
            self.fake.views[number] = view(number)
            self.fake.checks[number] = ok([check("build", "pass")])
            self.fake.threads[number] = [thread_page([])]

    def run_state(self, argv):
        output = io.StringIO()
        with (
            patch("codex_devtools.pr_state.subprocess.run", side_effect=self.fake),
            contextlib.redirect_stdout(output),
        ):
            code = main(["pr", "state", *argv])
        return code, output.getvalue().splitlines()

    def test_states_and_twelve_character_head(self):
        self.fake.views = {
            178: view(178),
            179: view(179, draft=True),
            180: view(180, state="MERGED"),
            181: view(181, state="CLOSED"),
        }
        for number in (180, 181):
            self.fake.checks[number] = ok([check("build", "pass")])
            self.fake.threads[number] = [thread_page([], number=number)]
        code, lines = self.run_state(["178", "179", "180", "181", "-R", REPO])
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith(f"#178 open head={HEAD[:12]} "))
        self.assertTrue(lines[1].startswith("#179 draft head="))
        self.assertTrue(lines[2].startswith("#180 merged head="))
        self.assertTrue(lines[3].startswith("#181 closed head="))
        self.assertNotIn(HEAD, "\n".join(lines))

    def test_check_counts_and_failing_names_with_gh_exit_one(self):
        self.fake.checks[178] = (
            1,
            json.dumps(
                [
                    check("build", "pass"),
                    check("lint", "fail"),
                    check("docs", "pending"),
                    check("deploy", "skipping"),
                ]
            ),
            "",
        )
        code, lines = self.run_state(["178", "-R", REPO])
        self.assertEqual(code, 0)
        self.assertIn(
            'checks: pass=1 fail=1 pending=1 other=1 failing=["lint"]', lines[0]
        )

    def test_zero_checks_print_no_checks_never_ok(self):
        cases = {
            "empty list": ok([]),
            "gh text with exit 1": (
                1,
                "",
                "no checks reported on the 'main' branch\n",
            ),
        }
        for label, spec in cases.items():
            with self.subTest(label):
                self.fake.checks[178] = spec
                code, lines = self.run_state(["178", "-R", REPO])
                self.assertEqual(code, 0)
                self.assertIn("checks: no checks", lines[0])
                self.assertNotIn("ok", lines[0])

    def test_unresolved_threads_are_counted_across_all_pages(self):
        self.fake.threads[178] = [
            thread_page(
                [("t1", False), ("t2", True)], has_next=True, cursor="cursor-1"
            ),
            thread_page([("t3", False), ("t4", False)]),
        ]
        code, lines = self.run_state(["178", "-R", REPO])
        self.assertEqual(code, 0)
        self.assertIn("unresolved_threads=3", lines[0])

    def test_thread_query_failure_is_an_error_line_never_zero_threads(self):
        self.fake.threads[178] = [(1, "", "HTTP 502")]
        code, lines = self.run_state(["178", "-R", REPO])
        self.assertEqual(code, 2)
        self.assertTrue(lines[0].startswith("#178 error: "))
        self.assertNotIn("unresolved_threads", lines[0])
        self.assertNotIn("0 threads", "\n".join(lines))

    def test_one_pr_error_does_not_hide_the_others(self):
        self.fake.views[178] = (1, "", "gh: not found")
        code, lines = self.run_state(["178", "179", "-R", REPO])
        self.assertEqual(code, 2)
        self.assertTrue(lines[0].startswith("#178 error: "))
        self.assertTrue(lines[1].startswith("#179 open head="))

    def test_default_repository_comes_from_the_current_checkout(self):
        code, lines = self.run_state(["178"])
        self.assertEqual(code, 0)
        self.assertTrue(lines[0].startswith("#178 open head="))
        self.assertIn(
            ["gh", "repo", "view", "--json", "nameWithOwner"], self.fake.calls
        )
        pr_view = next(c for c in self.fake.calls if c[:3] == ["gh", "pr", "view"])
        self.assertEqual(pr_view[pr_view.index("--repo") + 1], REPO)

    def test_json_output_has_full_values_and_error_entries(self):
        self.fake.checks[178] = ok([check("lint", "fail")])
        self.fake.threads[178] = [thread_page([("t1", False)])]
        self.fake.views[179] = (1, "", "gh: forbidden")
        code, lines = self.run_state(["178", "179", "-R", REPO, "--json"])
        self.assertEqual(code, 2)
        results = json.loads("\n".join(lines))
        self.assertEqual(results[0]["head_sha"], HEAD)
        self.assertEqual(results[0]["checks"]["failing"], ["lint"])
        self.assertEqual(results[0]["unresolved_threads"], 1)
        self.assertIsNone(results[0]["error"])
        self.assertEqual(results[1]["number"], 179)
        self.assertIn("gh pr view exited 1", results[1]["error"])

    def test_malformed_check_row_is_an_error_for_that_pr(self):
        bad = check("x", "pass")
        bad["bucket"] = "unknown-bucket"
        self.fake.checks[178] = ok([bad])
        code, lines = self.run_state(["178", "-R", REPO])
        self.assertEqual(code, 2)
        self.assertTrue(lines[0].startswith("#178 error: "))
        self.assertNotIn("checks: pass", lines[0])

    def test_checks_gh_failure_without_json_is_an_error(self):
        self.fake.checks[178] = (1, "not json", "error connecting to api")
        code, lines = self.run_state(["178", "-R", REPO])
        self.assertEqual(code, 2)
        self.assertTrue(lines[0].startswith("#178 error: "))
        self.assertNotIn("no checks", lines[0])

    def test_head_moving_between_reads_is_an_error(self):
        self.fake.threads[178] = [thread_page([], head=OTHER_HEAD)]
        code, lines = self.run_state(["178", "-R", REPO])
        self.assertEqual(code, 2)
        self.assertIn("head changed", lines[0])

    def test_invalid_repository_or_number_fails_before_any_pr_query(self):
        code, lines = self.run_state(["0", "-R", "not a repo"])
        self.assertEqual(code, 2)
        self.assertEqual(len(lines), 1)
        self.assertIn("error", lines[0])
        self.assertFalse(any(c[:3] == ["gh", "pr", "view"] for c in self.fake.calls))


if __name__ == "__main__":
    unittest.main()
