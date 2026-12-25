import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from codex_devtools.cli import main

PY = sys.executable
NODE_INFO = "\u2139"  # node --test spec reporter summary prefix


def py(code):
    return [PY, "-c", textwrap.dedent(code)]


def cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(["test", "run", *args])
    return code, out.getvalue()


def write_module(directory, name, body):
    Path(directory, name).write_text(textwrap.dedent(body), encoding="utf-8")


def unittest_cmd(directory):
    return [PY, "-m", "unittest", "discover", "-s", directory, "-t", directory]


def assert_gone(testcase, pid):
    deadline = time.monotonic() + 5
    while True:
        stat = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if not stat or stat.startswith("Z"):
            return
        if time.monotonic() > deadline:
            testcase.fail(f"process {pid} still running after the runner stopped")
        time.sleep(0.1)


PASS_WITH_CHILD = """
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
with open({pidfile!r}, "w") as handle:
    handle.write(str(child.pid))
print("1 passed in 0.01s")
"""

GRANDCHILD_CODE = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
open({pidfile!r}, "w").write(str(child.pid))
time.sleep(120)
"""


class RealUnittestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_passing_run_with_skip_exits_zero(self):
        write_module(
            self.dir,
            "test_pass.py",
            """
            import unittest
            class T(unittest.TestCase):
                def test_a(self): pass
                def test_b(self): pass
                @unittest.skip("not here")
                def test_c(self): pass
            """,
        )
        code, out = cli("--", *unittest_cmd(self.dir))
        self.assertEqual(code, 0, out)
        self.assertIn("passed=2 failed=0 skipped=1 total=3", out)
        self.assertIn("framework: unittest", out)

    def test_failures_and_errors_are_named_and_exit_one(self):
        write_module(
            self.dir,
            "test_fail.py",
            """
            import unittest
            class T(unittest.TestCase):
                def test_bad(self): self.assertEqual(1, 2)
                def test_err(self): raise RuntimeError("boom")
                def test_ok(self): pass
            """,
        )
        code, out = cli("--", *unittest_cmd(self.dir))
        self.assertEqual(code, 1, out)
        self.assertIn("failed=2", out)
        self.assertIn("test_bad", out)
        self.assertIn("test_err", out)

    def test_subtest_failures_outnumbering_tests_name_and_exit_one(self):
        write_module(
            self.dir,
            "test_sub.py",
            """
            import unittest
            class T(unittest.TestCase):
                def test_many(self):
                    for i in range(5):
                        with self.subTest(i=i):
                            self.fail("bad")
                def test_ok(self): pass
            """,
        )
        code, out = cli("--", *unittest_cmd(self.dir))
        self.assertEqual(code, 1, out)
        self.assertIn("failed=5", out)
        self.assertIn("total=2", out)
        self.assertIn("passed=unknown", out)
        self.assertNotRegex(out, r"passed=\d")
        self.assertIn("test_many", out)

    def test_empty_discovery_is_zero_tests_and_fails(self):
        code, out = cli("--", *unittest_cmd(self.dir))
        self.assertEqual(code, 1, out)
        self.assertIn("no tests ran", out)

    def test_only_skipped_tests_is_not_a_pass(self):
        write_module(
            self.dir,
            "test_skip.py",
            """
            import unittest
            class T(unittest.TestCase):
                @unittest.skip("later")
                def test_a(self): pass
            """,
        )
        code, out = cli("--", *unittest_cmd(self.dir))
        self.assertEqual(code, 1, out)
        self.assertIn("all tests skipped", out)


class FakeOutputTests(unittest.TestCase):
    def test_pytest_passing_summary_exits_zero(self):
        code, out = cli("--", *py("print('...'); print('3 passed in 0.02s')"))
        self.assertEqual(code, 0, out)
        self.assertIn("passed=3 failed=0 skipped=0 total=3", out)
        self.assertIn("framework: pytest", out)

    def test_pytest_decorated_summary_counts_skips(self):
        code, out = cli("--", *py("print('==== 2 passed, 1 skipped in 0.10s ===='); "))
        self.assertEqual(code, 0, out)
        self.assertIn("passed=2 failed=0 skipped=1 total=3", out)

    def test_pytest_failures_and_errors_are_named(self):
        code, out = cli(
            "--",
            *py(
                """
                print("FAILED tests/test_a.py::test_x - assert 1 == 2")
                print("ERROR tests/test_b.py::test_setup - boom")
                print("1 failed, 1 passed, 1 error in 0.1s")
                raise SystemExit(1)
                """
            ),
        )
        self.assertEqual(code, 1, out)
        self.assertIn("failed=2", out)
        self.assertIn("tests/test_a.py::test_x", out)
        self.assertIn("tests/test_b.py::test_setup", out)

    def test_pytest_subtests_plugin_words_do_not_block_a_pass(self):
        code, out = cli("--", *py("print('41 passed, 34 subtests passed in 7.43s')"))
        self.assertEqual(code, 0, out)
        self.assertIn("passed=41 failed=0 skipped=0 total=41", out)

    def test_pytest_no_tests_ran_fails(self):
        code, out = cli(
            "--", *py("print('no tests ran in 0.01s'); raise SystemExit(5)")
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no tests ran", out)

    def test_nonzero_exit_with_all_passing_counts_is_not_a_pass(self):
        code, out = cli("--", *py("print('2 passed in 0.1s'); raise SystemExit(3)"))
        self.assertEqual(code, 1, out)
        self.assertIn("exit 3", out)

    def test_tap_passing_run_with_skip_exits_zero(self):
        code, out = cli(
            "--",
            *py(
                """
                print("TAP version 13")
                print("ok 1 - a")
                print("ok 2 - b # SKIP")
                print("1..2")
                print("# tests 2")
                print("# pass 1")
                print("# fail 0")
                print("# skipped 1")
                print("# todo 0")
                print("# cancelled 0")
                """
            ),
        )
        self.assertEqual(code, 0, out)
        self.assertIn("passed=1 failed=0 skipped=1 total=2", out)
        self.assertIn("framework: tap", out)

    def test_tap_failure_is_named(self):
        code, out = cli(
            "--",
            *py(
                """
                print("not ok 1 - bad case")
                print("# tests 1")
                print("# pass 0")
                print("# fail 1")
                raise SystemExit(1)
                """
            ),
        )
        self.assertEqual(code, 1, out)
        self.assertIn("bad case", out)

    def test_tap_zero_tests_fails(self):
        code, out = cli(
            "--",
            *py("print('# tests 0'); print('# pass 0'); print('# fail 0')"),
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no tests ran", out)

    def test_node_spec_summary_passing_exits_zero(self):
        code, out = cli(
            "--",
            *py(
                f"""
                for line in [
                    "{NODE_INFO} tests 2", "{NODE_INFO} suites 0",
                    "{NODE_INFO} pass 2", "{NODE_INFO} fail 0",
                    "{NODE_INFO} cancelled 0", "{NODE_INFO} skipped 0",
                    "{NODE_INFO} todo 0",
                ]:
                    print(line)
                """
            ),
        )
        self.assertEqual(code, 0, out)
        self.assertIn("passed=2 failed=0 skipped=0 total=2", out)
        self.assertIn("framework: node-spec", out)

    def test_two_unittest_summaries_in_one_log_are_unverified(self):
        # Each case isolates one guard: two "Ran" lines, or two result lines.
        cases = {
            "two complete summaries": (
                'print("Ran 1 test in 0.001s"); print(); print("OK")\n'
                'print("Ran 1 test in 0.001s"); print(); print("OK")'
            ),
            "two Ran lines, one result": (
                'print("Ran 1 test in 0.001s"); print("Ran 3 tests in 0.001s")\n'
                'print(); print("OK")'
            ),
            "one Ran line, two results": (
                'print("Ran 2 tests in 0.001s"); print(); print("OK"); print("OK")'
            ),
        }
        for label, body in cases.items():
            with self.subTest(case=label):
                code, out = cli("--", *py(body))
                self.assertEqual(code, 2, out)
                self.assertIn("unrecognised", out)
                self.assertNotIn("passed=", out)

    def test_two_pytest_summaries_in_one_log_are_unverified(self):
        code, out = cli(
            "--",
            *py("print('1 passed in 0.1s'); print('1 passed in 0.2s')"),
        )
        self.assertEqual(code, 2, out)
        self.assertIn("unrecognised", out)
        self.assertNotIn("passed=", out)

    def test_duplicate_tap_counts_are_unverified(self):
        code, out = cli(
            "--",
            *py(
                """
                print("ok 1 - a")
                for _ in range(2):
                    print("# tests 1"); print("# pass 1"); print("# fail 0")
                """
            ),
        )
        self.assertEqual(code, 2, out)
        self.assertIn("unrecognised", out)
        self.assertNotIn("passed=", out)

    def test_status_word_disagreeing_with_counts_is_unverified(self):
        cases = {
            "FAILED with zero failures": "FAILED (failures=0)",
            "OK with a failure": "OK (failures=1)",
        }
        for label, status in cases.items():
            with self.subTest(case=label):
                code, out = cli(
                    "--",
                    *py(
                        f"""
                        print("Ran 1 test in 0.001s"); print()
                        print({status!r})
                        """
                    ),
                )
                self.assertEqual(code, 2, out)
                self.assertIn("unrecognised", out)

    def test_node_cancelled_counts_as_failed(self):
        code, out = cli(
            "--",
            *py(
                f"""
                for line in [
                    "{NODE_INFO} tests 2", "{NODE_INFO} pass 1",
                    "{NODE_INFO} fail 0", "{NODE_INFO} cancelled 1",
                    "{NODE_INFO} skipped 0", "{NODE_INFO} todo 0",
                ]:
                    print(line)
                """
            ),
        )
        self.assertEqual(code, 1, out)
        self.assertIn("passed=1 failed=1 skipped=0 total=2", out)

    def test_unrecognised_output_is_exit_two_with_tail(self):
        code, out = cli(
            "--lines",
            "3",
            "--",
            *py("for i in range(1, 31): print(f'row {i}')"),
        )
        self.assertEqual(code, 2, out)
        self.assertIn("unrecognised", out)
        self.assertIn("row 30", out)
        self.assertIn("row 28", out)
        self.assertNotIn("row 27", out)
        self.assertNotIn("passed=", out)

    def test_unrecognised_output_with_zero_exit_is_still_exit_two(self):
        code, out = cli("--", *py("print('hello')"))
        self.assertEqual(code, 2, out)
        self.assertIn("unrecognised", out)

    def test_two_recognised_summaries_are_ambiguous_exit_two(self):
        code, out = cli(
            "--",
            *py("print('1 passed in 0.1s'); print('# tests 1'); print('# pass 1')"),
        )
        self.assertEqual(code, 2, out)
        self.assertIn("ambiguous", out)

    def test_failing_names_are_capped_with_remainder(self):
        code, out = cli(
            "--lines",
            "5",
            "--",
            *py(
                """
                for i in range(25):
                    print(f"FAILED tests/t.py::test_n{i} - x")
                print("25 failed in 0.1s")
                raise SystemExit(1)
                """
            ),
        )
        self.assertEqual(code, 1, out)
        self.assertIn("tests/t.py::test_n4", out)
        self.assertNotIn("tests/t.py::test_n5\n", out)
        self.assertIn("and 20 more", out)


class ProcessControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pidfile = str(Path(self.tmp.name) / "child.pid")

    def tearDown(self):
        self.tmp.cleanup()

    def grandchild_pid(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            text = Path(self.pidfile).read_text() if Path(self.pidfile).exists() else ""
            if text.strip():
                return int(text)
            time.sleep(0.05)
        self.fail("grandchild did not start")

    def test_timeout_stops_whole_group_and_exits_two(self):
        started = time.monotonic()
        code, out = cli(
            "--timeout",
            "1",
            "--",
            *py(GRANDCHILD_CODE.format(pidfile=self.pidfile)),
        )
        self.assertEqual(code, 2, out)
        self.assertIn("timeout", out)
        self.assertLess(time.monotonic() - started, 30)
        assert_gone(self, int(Path(self.pidfile).read_text()))

    def test_child_left_in_group_after_normal_exit_is_stopped(self):
        code_text = PASS_WITH_CHILD.format(pidfile=self.pidfile)
        try:
            code, out = cli("--", *py(code_text))
            self.assertEqual(code, 0, out)
            assert_gone(self, int(Path(self.pidfile).read_text()))
        finally:
            text = Path(self.pidfile).read_text() if Path(self.pidfile).exists() else ""
            if text.strip():
                with contextlib.suppress(OSError):
                    os.kill(int(text), signal.SIGKILL)

    def test_missing_executable_is_exit_two(self):
        code, out = cli("--", "/nonexistent/no-such-test-tool")
        self.assertEqual(code, 2, out)
        self.assertIn("not-started", out)

    def test_missing_command_is_exit_two(self):
        code, out = cli("--")
        self.assertEqual(code, 2, out)

    def test_signal_from_background_job_stops_group(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                Path(self.pidfile).unlink(missing_ok=True)
                runner = subprocess.Popen(
                    [
                        # Mirror a background job whose inherited SIGINT is ignored.
                        "/bin/sh",
                        "-c",
                        'trap "" INT; exec "$0" "$@"',
                        PY,
                        "-m",
                        "codex_devtools",
                        "test",
                        "run",
                        "--timeout",
                        "60",
                        "--",
                        *py(GRANDCHILD_CODE.format(pidfile=self.pidfile)),
                    ],
                    cwd=str(REPO),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                try:
                    child = self.grandchild_pid()
                    runner.send_signal(sig)
                    output, _ = runner.communicate(timeout=30)
                except subprocess.TimeoutExpired:
                    runner.kill()
                    self.fail("runner did not stop after the signal")
                self.assertEqual(runner.returncode, 2, output.decode())
                self.assertIn(b"interrupted", output)
                assert_gone(self, child)


if __name__ == "__main__":
    unittest.main()
