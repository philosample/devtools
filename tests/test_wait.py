import argparse
import contextlib
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools import wait
from codex_devtools.cli import main


class FakeClock:
    """Deterministic clock. Each sleep advances time and may run a hook."""

    def __init__(self, on_sleep=None):
        self.now = 0.0
        self.on_sleep = on_sleep
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(len(self.sleeps))


def scripted(values):
    """Probe that returns each scripted value once, then repeats the last one."""
    items = list(values)
    calls = []

    def probe(pid):
        calls.append(pid)
        if len(items) > 1:
            return items.pop(0)
        return items[0]

    probe.calls = calls
    return probe


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(argv)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def ps_start(pid):
    result = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
        check=True,
    )
    return " ".join(result.stdout.split())


def spawn_sleeper(seconds):
    return subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({seconds})"]
    )


class ParserTests(unittest.TestCase):
    def test_bad_pid_port_deadline_poll_and_start_time_are_rejected(self):
        bad = {
            wait.parse_pid: ["0", "-1", "abc", "nan", "1e3", "", "1.5", "9999999999"],
            wait.parse_port: ["0", "65536", "-1", "http", "", "80.0"],
            wait.parse_deadline: ["0", "-1", "nan", "inf", "-inf", "abc", ""],
            wait.parse_poll: ["0", "-0.5", "nan", "inf", "100", "x"],
            wait.parse_start_time: ["Monday", "Mon Jan 1 00:00 2001", ""],
        }
        for parser, values in bad.items():
            for value in values:
                with (
                    self.subTest(parser=parser.__name__, value=value),
                    self.assertRaises(argparse.ArgumentTypeError),
                ):
                    parser(value)

    def test_good_values_are_accepted_and_start_time_is_normalized(self):
        self.assertEqual(wait.parse_pid("4242"), 4242)
        self.assertEqual(wait.parse_port("65535"), 65535)
        self.assertEqual(wait.parse_deadline("0.5"), 0.5)
        self.assertEqual(wait.parse_poll("0.05"), 0.05)
        self.assertEqual(
            wait.parse_start_time("Mon Jan  1 00:00:00 2001"),
            "Mon Jan 1 00:00:00 2001",
        )


class CliUsageTests(unittest.TestCase):
    def test_deadline_is_required_and_must_be_finite_and_positive(self):
        with tempfile.TemporaryDirectory() as directory:
            target = str(Path(directory) / "x")
            code, _, err = run_main(["wait", "file", "--path", target])
            self.assertEqual(code, 2)
            self.assertIn("--timeout-seconds", err)
            for value in ("nan", "0", "-3", "inf"):
                with self.subTest(value=value):
                    code, _, err = run_main(
                        [
                            "wait",
                            "file",
                            "--path",
                            target,
                            "--timeout-seconds",
                            value,
                        ]
                    )
                    self.assertEqual(code, 2)
                    self.assertIn("--timeout-seconds", err)

    def test_process_needs_exactly_one_of_start_or_end(self):
        base = ["wait", "process", "--pid", "4242", "--timeout-seconds", "1"]
        self.assertEqual(run_main(base)[0], 2)
        self.assertEqual(run_main(base + ["--start", "--end"])[0], 2)

    def test_start_time_is_only_valid_with_end(self):
        code, _, err = run_main(
            [
                "wait",
                "process",
                "--start",
                "--pid",
                "4242",
                "--start-time",
                "Mon Jan 1 00:00:00 2001",
                "--timeout-seconds",
                "1",
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn("--end", err)


class ProcessWaitTests(unittest.TestCase):
    def test_end_on_real_child_exit_is_met_without_signalling(self):
        child = spawn_sleeper(1.0)
        try:
            pid = child.pid
            pinned = ps_start(pid)
            with patch("os.kill", side_effect=AssertionError("wait sent a signal")):
                code, out, _ = run_main(
                    [
                        "wait",
                        "process",
                        "--end",
                        "--pid",
                        str(pid),
                        "--start-time",
                        pinned,
                        "--timeout-seconds",
                        "20",
                        "--poll-seconds",
                        "0.05",
                    ]
                )
        finally:
            child.wait(timeout=10)
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["status"], "met")
        # The child is not reaped while waiting, so it is seen as an unreaped exit.
        self.assertEqual(result["met_by"], "exited_unreaped")
        self.assertEqual(
            result["identity"], {"start_time": pinned, "source": "argument"}
        )

    def test_end_without_pinned_start_captures_identity_at_first_sight(self):
        child = spawn_sleeper(1.0)
        try:
            pinned = ps_start(child.pid)
            code, out, _ = run_main(
                [
                    "wait",
                    "process",
                    "--end",
                    "--pid",
                    str(child.pid),
                    "--timeout-seconds",
                    "20",
                    "--poll-seconds",
                    "0.05",
                ]
            )
        finally:
            child.wait(timeout=10)
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(
            result["identity"], {"start_time": pinned, "source": "first_sight"}
        )

    def test_end_refuses_a_pid_that_is_not_running_at_first_sight(self):
        child = spawn_sleeper(0.0)
        pid = child.pid
        child.wait(timeout=10)
        code, out, _ = run_main(
            [
                "wait",
                "process",
                "--end",
                "--pid",
                str(pid),
                "--timeout-seconds",
                "5",
            ]
        )
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertEqual(result["status"], "error")
        self.assertIn("not running", result["error"])

    def test_end_refuses_a_pinned_start_time_that_does_not_match(self):
        child = spawn_sleeper(1.5)
        try:
            code, out, _ = run_main(
                [
                    "wait",
                    "process",
                    "--end",
                    "--pid",
                    str(child.pid),
                    "--start-time",
                    "Mon Jan 1 00:00:00 2001",
                    "--timeout-seconds",
                    "5",
                ]
            )
        finally:
            child.wait(timeout=10)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "error")

    def test_timeout_reports_last_seen_and_exits_3(self):
        child = spawn_sleeper(2.0)
        try:
            code, out, _ = run_main(
                [
                    "wait",
                    "process",
                    "--end",
                    "--pid",
                    str(child.pid),
                    "--timeout-seconds",
                    "0.3",
                    "--poll-seconds",
                    "0.05",
                ]
            )
        finally:
            child.wait(timeout=10)
        self.assertEqual(code, 3)
        result = json.loads(out)
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(result["last_seen"].startswith("running"), result["last_seen"])

    def test_zombie_counts_as_ended(self):
        probe = scripted(
            [("Mon Jan 1 00:00:00 2001", "Ss"), ("Mon Jan 1 00:00:00 2001", "Z")]
        )
        clock = FakeClock()
        result = wait.wait_process(
            "end",
            4242,
            timeout_seconds=10,
            poll_seconds=0.1,
            probe=probe,
            clock=clock,
            sleep=clock.sleep,
        )
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["met_by"], "exited_unreaped")

    def test_reused_pid_with_a_different_start_counts_as_replaced(self):
        probe = scripted(
            [
                ("Mon Jan 1 00:00:00 2001", "S"),
                ("Mon Jan 1 00:00:00 2001", "S"),
                ("Tue Jan 2 00:00:00 2002", "S"),
            ]
        )
        clock = FakeClock()
        result = wait.wait_process(
            "end",
            4242,
            timeout_seconds=10,
            poll_seconds=0.1,
            probe=probe,
            clock=clock,
            sleep=clock.sleep,
        )
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["met_by"], "replaced")
        self.assertEqual(result["observed"]["start_time"], "Tue Jan 2 00:00:00 2002")
        # First observation, one still-running poll, then the replacement.
        self.assertEqual(len(clock.sleeps), 1)

    def test_end_requires_the_pinned_identity_to_match_at_first_sight(self):
        probe = scripted([("Mon Jan 1 00:00:00 2001", "S")])
        clock = FakeClock()
        with self.assertRaises(wait.WaitPreconditionError):
            wait.wait_process(
                "end",
                4242,
                timeout_seconds=1,
                start_time="Tue Jan 2 00:00:00 2002",
                probe=probe,
                clock=clock,
                sleep=clock.sleep,
            )

    def test_start_is_met_when_a_free_pid_becomes_a_process(self):
        probe = scripted([None, None, ("Mon Jan 1 00:00:00 2001", "S")])
        clock = FakeClock()
        result = wait.wait_process(
            "start",
            4242,
            timeout_seconds=10,
            poll_seconds=0.1,
            probe=probe,
            clock=clock,
            sleep=clock.sleep,
        )
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["met_by"], "started")
        self.assertEqual(result["observed"]["start_time"], "Mon Jan 1 00:00:00 2001")

    def test_start_refuses_a_pid_already_present(self):
        probe = scripted([("Mon Jan 1 00:00:00 2001", "S")])
        clock = FakeClock()
        with self.assertRaises(wait.WaitPreconditionError):
            wait.wait_process(
                "start",
                4242,
                timeout_seconds=1,
                probe=probe,
                clock=clock,
                sleep=clock.sleep,
            )

    def test_deadline_without_condition_is_a_timeout_with_last_seen(self):
        probe = scripted([("Mon Jan 1 00:00:00 2001", "S")])
        clock = FakeClock()
        result = wait.wait_process(
            "end",
            4242,
            timeout_seconds=1.0,
            poll_seconds=0.3,
            probe=probe,
            clock=clock,
            sleep=clock.sleep,
        )
        self.assertEqual(result["status"], "timeout")
        self.assertIsNone(result["met_by"])
        self.assertGreaterEqual(result["elapsed_seconds"], 1.0)
        self.assertTrue(result["last_seen"].startswith("running"))
        self.assertLessEqual(max(clock.sleeps), 0.3)

    def test_probe_reads_this_process_and_reports_an_absent_pid(self):
        start, state = wait.probe_process(os.getpid())
        self.assertEqual(start, ps_start(os.getpid()))
        self.assertTrue(state)
        child = spawn_sleeper(0.0)
        pid = child.pid
        child.wait(timeout=10)
        self.assertIsNone(wait.probe_process(pid))

    def test_ps_failure_is_a_precondition_error_not_an_absent_process(self):
        failed = subprocess.CompletedProcess(["ps"], 2, "", "boom")
        with (
            patch("codex_devtools.wait.subprocess.run", return_value=failed),
            self.assertRaises(wait.WaitPreconditionError),
        ):
            wait.probe_process(4242)

    def test_unexpected_ps_output_is_rejected(self):
        odd = subprocess.CompletedProcess(["ps"], 0, "garbage\n", "")
        with (
            patch("codex_devtools.wait.subprocess.run", return_value=odd),
            self.assertRaises(wait.WaitPreconditionError),
        ):
            wait.probe_process(4242)

    def test_cli_ps_failure_returns_exit_1_with_one_json_object(self):
        failed = subprocess.CompletedProcess(["ps"], 2, "", "boom")
        with patch("codex_devtools.wait.subprocess.run", return_value=failed):
            code, out, _ = run_main(
                ["wait", "process", "--end", "--pid", "4242", "--timeout-seconds", "1"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "error")


class FileWaitTests(unittest.TestCase):
    def test_file_created_during_wait_is_met_with_content_hash(self):
        content = b"ready\n"
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "ready.txt"

            def create(call):
                if call == 2:
                    target.write_bytes(content)

            clock = FakeClock(on_sleep=create)
            result = wait.wait_file(
                target,
                timeout_seconds=10,
                poll_seconds=0.1,
                clock=clock,
                sleep=clock.sleep,
            )
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["bytes"], len(content))
        self.assertIs(result["json"], False)
        self.assertEqual(result["sha256"], hashlib.sha256(content).hexdigest())

    def test_json_wait_ignores_partial_writes_until_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state.json"

            def write(call):
                if call == 1:
                    target.write_text('{"a":')
                elif call == 2:
                    target.write_text('{"a": 1}')

            clock = FakeClock(on_sleep=write)
            result = wait.wait_file(
                target,
                timeout_seconds=10,
                poll_seconds=0.1,
                expect_json=True,
                clock=clock,
                sleep=clock.sleep,
            )
        self.assertEqual(result["status"], "met")
        self.assertIs(result["json"], True)
        self.assertEqual(result["observations"], 3)

    def test_json_wait_rejects_non_standard_constants(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state.json"
            target.write_text('{"a": NaN}')
            clock = FakeClock()
            result = wait.wait_file(
                target,
                timeout_seconds=0.2,
                poll_seconds=0.1,
                expect_json=True,
                clock=clock,
                sleep=clock.sleep,
            )
        self.assertEqual(result["status"], "timeout")
        self.assertIn("not valid JSON", result["last_seen"])

    def test_directory_at_the_path_is_not_a_regular_file(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = FakeClock()
            result = wait.wait_file(
                Path(directory),
                timeout_seconds=0.2,
                poll_seconds=0.1,
                clock=clock,
                sleep=clock.sleep,
            )
        self.assertEqual(result["status"], "timeout")
        self.assertIn("not a regular file", result["last_seen"])

    def test_missing_file_timeout_on_the_cli_exits_3(self):
        with tempfile.TemporaryDirectory() as directory:
            target = str(Path(directory) / "never.txt")
            code, out, _ = run_main(
                [
                    "wait",
                    "file",
                    "--path",
                    target,
                    "--timeout-seconds",
                    "0.2",
                    "--poll-seconds",
                    "0.05",
                ]
            )
        self.assertEqual(code, 3)
        result = json.loads(out)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["last_seen"], "missing")


class PortWaitTests(unittest.TestCase):
    def test_listening_loopback_port_is_met_on_the_cli(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            code, out, _ = run_main(
                [
                    "wait",
                    "port",
                    "--port",
                    str(port),
                    "--timeout-seconds",
                    "5",
                    "--poll-seconds",
                    "0.05",
                ]
            )
        finally:
            listener.close()
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["host"], "127.0.0.1")
        self.assertEqual(result["port"], port)

    def test_closed_port_times_out_with_the_refusal_as_last_seen(self):
        probe_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe_socket.bind(("127.0.0.1", 0))
        port = probe_socket.getsockname()[1]
        probe_socket.close()
        code, out, _ = run_main(
            [
                "wait",
                "port",
                "--port",
                str(port),
                "--timeout-seconds",
                "0.3",
                "--poll-seconds",
                "0.05",
            ]
        )
        self.assertEqual(code, 3)
        result = json.loads(out)
        self.assertEqual(result["status"], "timeout")
        self.assertIn("connect", result["last_seen"])

    def test_port_that_opens_during_the_wait_is_detected(self):
        attempts = iter([(False, "refused"), (False, "refused"), (True, "")])

        def connect(port):
            return next(attempts)

        clock = FakeClock()
        result = wait.wait_port(
            8080,
            timeout_seconds=10,
            poll_seconds=0.1,
            connect=connect,
            clock=clock,
            sleep=clock.sleep,
        )
        self.assertEqual(result["status"], "met")
        self.assertEqual(result["observations"], 3)

    def test_port_check_connects_only_to_loopback(self):
        addresses = []

        def record(address, timeout=None):
            addresses.append(address)
            raise ConnectionRefusedError(111, "Connection refused")

        with patch("codex_devtools.wait.socket.create_connection", side_effect=record):
            result = wait.wait_port(9, timeout_seconds=0.1, poll_seconds=0.05)
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(addresses)
        self.assertEqual(set(addresses), {("127.0.0.1", 9)})


if __name__ == "__main__":
    unittest.main()
