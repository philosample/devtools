"""Proves the Linux/macOS pytest partition is exact, disjoint, and non-vacuous."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from platform_selection import (
    MACOS_ONLY_FILE,
    SELECTION_ENV,
    find_stale_entries,
    load_macos_only,
    read_selection,
    select_ids,
)

REPO = Path(__file__).resolve().parents[1]


def collect(selection: str | None) -> list[str]:
    env = os.environ.copy()
    env.pop(SELECTION_ENV, None)
    if selection is not None:
        env[SELECTION_ENV] = selection
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"collection with {selection!r} exited {completed.returncode}:\n"
            f"{completed.stdout[-800:]}{completed.stderr[-800:]}"
        )
    return [line.strip() for line in completed.stdout.splitlines() if "::" in line]


class MacOSPartitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full = collect(None)
        cls.linux = collect("linux")
        cls.macos = collect("macos")
        cls.entries = load_macos_only()

    def test_collections_are_non_empty(self):
        self.assertGreater(len(self.full), 0)
        self.assertGreater(len(self.linux), 0)
        self.assertGreater(len(self.macos), 0)

    def test_linux_and_macos_partition_the_full_suite(self):
        self.assertEqual(len(set(self.full)), len(self.full), "duplicate node ids")
        self.assertEqual(set(self.linux) & set(self.macos), set())
        self.assertEqual(set(self.linux) | set(self.macos), set(self.full))
        self.assertEqual(len(self.linux) + len(self.macos), len(self.full))

    def test_unset_and_all_select_everything(self):
        self.assertEqual(collect("all"), self.full)

    def test_every_macos_entry_still_collects(self):
        self.assertEqual(find_stale_entries(self.entries, self.full), [])

    def test_reasonless_entry_fails_to_load(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "macos-only.txt"
            path.write_text("tests/test_x.py::T::test_a |   \n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "needs '| reason'"):
                load_macos_only(path)
            path.write_text("tests/test_x.py::T::test_a\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "needs '| reason'"):
                load_macos_only(path)

    def test_stale_entry_is_reported(self):
        stale = [("tests/test_gone.py::T::test_removed", "reason")]
        self.assertEqual(
            find_stale_entries(stale, self.full),
            ["tests/test_gone.py::T::test_removed"],
        )

    def test_zero_selected_tests_fail(self):
        with self.assertRaisesRegex(ValueError, "zero tests"):
            select_ids(["tests/test_a.py::test_a"], [], "macos")
        with self.assertRaisesRegex(ValueError, "zero tests"):
            select_ids(
                ["tests/test_a.py::test_a"], [("tests/test_a.py", "why")], "linux"
            )

    def test_invalid_selection_value_fails(self):
        with self.assertRaisesRegex(ValueError, "DEVTOOLS_TEST_SELECTION"):
            read_selection({SELECTION_ENV: "windows"})

    def test_macos_only_file_exists_in_repo(self):
        self.assertTrue(MACOS_ONLY_FILE.is_file(), MACOS_ONLY_FILE)


if __name__ == "__main__":
    unittest.main()
