"""Run one test command and print a compact, verified summary.

The command runs without a shell, in its own session and process group. Its
combined output goes to a temporary log; only the counts, failing test names,
and the log path are printed. A pass needs a recognised unittest, pytest, TAP,
or node --test summary with at least one passing test and exit status 0.
Everything else is a failure (exit 1) or unverifiable (exit 2).
"""

from __future__ import annotations

import math
import os
import re
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TIMEOUT_SECONDS = 600.0
DEFAULT_LINES = 20
GRACE_SECONDS = 2.0
POLL_SECONDS = 0.2

EXIT_PASS = 0
EXIT_FAILED = 1
EXIT_UNVERIFIED = 2


@dataclass
class Summary:
    framework: str
    total: int = 0
    passed: int | None = 0  # None when the output cannot establish it
    failed: int = 0
    skipped: int = 0
    failing: list[str] = field(default_factory=list)


@dataclass
class Run:
    status: str  # exited, timeout, interrupted, not-started
    returncode: int | None
    seconds: float
    log: Path
    notes: str = ""


_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in [0-9.]+s$", re.MULTILINE)
_UNITTEST_END = re.compile(r"^(OK|FAILED)(?: \((.*)\))?$", re.MULTILINE)
_UNITTEST_NAME = re.compile(r"^(?:FAIL|ERROR|UNEXPECTED SUCCESS): (.+)$", re.MULTILINE)
_PAIR = re.compile(r"([a-z ]+?)=(\d+)")

_PYTEST_SUMMARY = re.compile(
    # Plugin words such as "subtests passed" are accepted and ignored below.
    r"^(?:=+ )?((?:\d+ [a-z]+(?: [a-z]+)?(?:, )?)+|no tests ran) in [0-9][^\n]*$",
    re.MULTILINE,
)
_PYTEST_COUNT = re.compile(r"(\d+) (\w+)")
_PYTEST_NAME = re.compile(r"^(?:FAILED|ERROR) (\S.*?)(?: - .*)?$", re.MULTILINE)

_TAP_COUNT = re.compile(
    r"^# (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$", re.MULTILINE
)
_TAP_NOT_OK = re.compile(r"^\s*not ok \d+ - (.+?)\s*$", re.MULTILINE)
_NODE_COUNT = re.compile(
    r"^\u2139 (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$", re.MULTILINE
)
_NODE_FAIL = re.compile(r"^\s*\u2716 (.+?)(?: \([0-9.]+ms\))?\s*$", re.MULTILINE)


def _dedupe(names: list[str]) -> list[str]:
    return list(dict.fromkeys(name for name in names if name))


def _parse_unittest(text: str) -> Summary | None:
    ran = _UNITTEST_RAN.findall(text)
    if len(ran) != 1:
        return None
    total = int(ran[0])
    if total == 0:
        return Summary("unittest")
    ends = _UNITTEST_END.findall(text)
    if len(ends) != 1:
        return None
    word, details = ends[0]
    counts = {key.strip(): int(value) for key, value in _PAIR.findall(details)}
    failed = (
        counts.get("failures", 0)
        + counts.get("errors", 0)
        + counts.get("unexpected successes", 0)
    )
    if (word == "FAILED") != (failed > 0):
        return None
    skipped = counts.get("skipped", 0)
    # subTest failures are counted per subtest, so they can outnumber tests;
    # the passed count is then unknown rather than a guess.
    known = failed + skipped <= total
    return Summary(
        "unittest",
        total=total,
        passed=total - failed - skipped if known else None,
        failed=failed,
        skipped=skipped,
        failing=_dedupe(_UNITTEST_NAME.findall(text)),
    )


def _parse_pytest(text: str) -> Summary | None:
    found = _PYTEST_SUMMARY.findall(text)
    if len(found) != 1:
        return None
    body = found[0]
    if body == "no tests ran":
        return Summary("pytest")
    counts: dict[str, int] = {}
    for number, word in _PYTEST_COUNT.findall(body):
        counts[word] = counts.get(word, 0) + int(number)
    passed = counts.get("passed", 0) + counts.get("xpassed", 0)
    failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
    # xfailed is reported with skipped: it is neither a pass nor a failure.
    skipped = counts.get("skipped", 0) + counts.get("xfailed", 0)
    return Summary(
        "pytest",
        total=passed + failed + skipped,
        passed=passed,
        failed=failed,
        skipped=skipped,
        failing=_dedupe(_PYTEST_NAME.findall(text)),
    )


def _parse_counts(
    text: str, pattern: re.Pattern[str], framework: str, names: list[str]
) -> Summary | None:
    counts: dict[str, int] = {}
    for word, number in pattern.findall(text):
        if word in counts:
            return None
        counts[word] = int(number)
    if "tests" not in counts:
        return None
    total = counts["tests"]
    passed = counts.get("pass", 0)
    failed = counts.get("fail", 0) + counts.get("cancelled", 0)
    skipped = counts.get("skipped", 0) + counts.get("todo", 0)
    if passed + failed + skipped != total:
        return None
    if total == 0:
        return Summary(framework)
    return Summary(
        framework,
        total=total,
        passed=passed,
        failed=failed,
        skipped=skipped,
        failing=_dedupe(names),
    )


def _parse_tap(text: str) -> Summary | None:
    return _parse_counts(text, _TAP_COUNT, "tap", _TAP_NOT_OK.findall(text))


def _parse_node_spec(text: str) -> Summary | None:
    names = [
        name for name in _NODE_FAIL.findall(text) if not name.endswith(":")
    ]  # skip the "failing tests:" heading
    return _parse_counts(text, _NODE_COUNT, "node-spec", names)


PARSERS = (_parse_unittest, _parse_pytest, _parse_tap, _parse_node_spec)


def parse_output(text: str) -> tuple[Summary | None, str]:
    """Return the one recognised summary, or None with the reason."""
    found = [summary for parser in PARSERS if (summary := parser(text)) is not None]
    if not found:
        return None, "unrecognised output"
    if len(found) > 1:
        names = ", ".join(summary.framework for summary in found)
        return None, f"ambiguous: {len(found)} summaries ({names})"
    return found[0], ""


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except OSError:
        pass


def _stop_group(proc: subprocess.Popen) -> None:
    _signal_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    _signal_group(proc.pid, signal.SIGKILL)
    proc.wait()


def run_command(argv: list[str], timeout: float, log: Path) -> Run:
    """Run argv in its own process group, bounded by timeout seconds."""
    received: list[int] = []

    def record(signum, _frame):
        received.append(signum)

    previous = {
        sig: signal.signal(sig, record) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    started = time.monotonic()
    try:
        with log.open("wb") as handle:
            try:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError as exc:
                return Run("not-started", None, 0.0, log, str(exc))
            status = "exited"
            deadline = started + timeout
            while True:
                if received:
                    status = "interrupted"
                    break
                if proc.poll() is not None:
                    break
                if time.monotonic() >= deadline:
                    status = "timeout"
                    break
                time.sleep(POLL_SECONDS)
            if status == "exited":
                # Stop anything the command left running in its group.
                _signal_group(proc.pid, signal.SIGKILL)
                returncode = proc.wait()
            else:
                _stop_group(proc)
                returncode = proc.returncode
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
    return Run(status, returncode, time.monotonic() - started, log)


def _show(count: int | None) -> str:
    return "unknown" if count is None else str(count)


def _tail(log: Path, lines: int) -> list[str]:
    text = log.read_text(encoding="utf-8", errors="replace")
    return text.splitlines()[-lines:] if lines else []


def run_tests(
    command: list[str],
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    lines: int = DEFAULT_LINES,
) -> tuple[int, str]:
    """Run one test command. Return (exit code, report text)."""
    if not command:
        raise ValueError("a test command is required after --")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("--timeout must be a positive number of seconds")
    if lines < 0:
        raise ValueError("--lines must be zero or more")
    log = Path(tempfile.mkdtemp(prefix="codex-test-run-")) / "output.log"
    run = run_command(command, timeout, log)
    footer = [f"duration: {run.seconds:.2f}s", f"log: {log}"]

    if run.status != "exited":
        detail = run.notes or (
            f"timeout after {timeout:g}s; process group stopped"
            if run.status == "timeout"
            else "signal received; process group stopped"
        )
        return EXIT_UNVERIFIED, "\n".join([f"result: {run.status} ({detail})", *footer])

    text = log.read_text(encoding="utf-8", errors="replace")
    summary, reason = parse_output(text)
    if summary is None:
        tail = _tail(log, lines)
        body = [f"  {line}" for line in tail]
        head = [
            f"result: unrecognised ({reason}); not a pass",
            f"exit: {run.returncode}",
        ]
        if tail:
            body = [f"last {len(tail)} log lines:", *body]
        return EXIT_UNVERIFIED, "\n".join([*head, *footer, *body])

    if summary.total == 0:
        result, code = "failed (no tests ran)", EXIT_FAILED
    elif summary.failed:
        result, code = f"failed ({summary.failed} failed)", EXIT_FAILED
    elif summary.passed == 0:
        result, code = "failed (all tests skipped)", EXIT_FAILED
    elif run.returncode != 0:
        result = f"failed (exit {run.returncode} with no failing test)"
        code = EXIT_FAILED
    else:
        result, code = "passed", EXIT_PASS

    head = [
        f"result: {result}",
        f"framework: {summary.framework}",
        (
            f"counts: passed={_show(summary.passed)} failed={summary.failed} "
            f"skipped={summary.skipped} total={summary.total}"
        ),
        f"exit: {run.returncode}",
    ]
    body: list[str] = []
    if summary.failing:
        shown = summary.failing[:lines]
        body.append(f"failing ({len(shown)} shown of {len(summary.failing)}):")
        body.extend(f"  - {name}" for name in shown)
        if len(summary.failing) > len(shown):
            body.append(f"  and {len(summary.failing) - len(shown)} more")
    return code, "\n".join([*head, *footer, *body])
