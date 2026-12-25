"""Wait once for a process event, a file, or a loopback TCP port, with a deadline.

Observation only. Process state comes from ``ps``; this module never sends a
signal. A port check connects to 127.0.0.1 and nothing else, then closes the
socket without sending data. Every wait has a required deadline and returns one
JSON-serializable result; a timeout reports what was last seen.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import socket
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

FORMAT = "codex-devtools-wait-v1"
DEFAULT_POLL_SECONDS = 0.25
MAX_POLL_SECONDS = 60.0
MAX_FILE_BYTES = 16 * 1024 * 1024
PS_TIMEOUT_SECONDS = 5.0
PORT_CONNECT_TIMEOUT_SECONDS = 0.5
LOOPBACK_HOST = "127.0.0.1"

_PID = re.compile(r"[1-9][0-9]{0,8}")
_PORT = re.compile(r"[1-9][0-9]{0,4}")
# `ps -o lstart=` under LC_ALL=C, after whitespace is collapsed (e.g. "Jan 1").
_START_TIME = re.compile(
    r"[A-Z][a-z]{2} [A-Z][a-z]{2} [0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4}"
)


class WaitPreconditionError(RuntimeError):
    """The wait cannot honestly begin or continue, such as an unverifiable pid."""


class ProbeTimedOut(Exception):
    """A ps probe ran past the bound it was given. The caller decides what it means."""


class DeadlineReached(Exception):
    """A probe could not answer before the deadline. The wait ends as a timeout."""


def _finite_seconds(text: str, name: str, maximum: float | None = None) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(f"{name} must be a number of seconds") from exc
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"{name} must be finite and greater than zero")
    if maximum is not None and value > maximum:
        raise argparse.ArgumentTypeError(f"{name} must be at most {maximum:g} seconds")
    return value


def parse_deadline(text: str) -> float:
    return _finite_seconds(text, "deadline (--timeout-seconds)")


def parse_poll(text: str) -> float:
    return _finite_seconds(text, "poll interval (--poll-seconds)", MAX_POLL_SECONDS)


def parse_pid(text: str) -> int:
    if _PID.fullmatch(text) is None:
        raise argparse.ArgumentTypeError("pid must be a positive decimal integer")
    return int(text)


def parse_port(text: str) -> int:
    if _PORT.fullmatch(text) is None or int(text) > 65535:
        raise argparse.ArgumentTypeError("port must be an integer from 1 to 65535")
    return int(text)


def parse_start_time(text: str) -> str:
    normalized = " ".join(text.split())
    if _START_TIME.fullmatch(normalized) is None:
        raise argparse.ArgumentTypeError(
            "start time must be the ps lstart form, e.g. 'Fri Dec 25 11:31:02 2026'"
        )
    return normalized


def probe_process(
    pid: int, timeout_seconds: float = PS_TIMEOUT_SECONDS
) -> tuple[str, str] | None:
    """Return (normalized start time, ps state) for pid, or None when absent.

    Uses only ``ps``, bounded by ``timeout_seconds``. Exit status 1 with no output
    means no such process. A ps that runs past the bound raises ProbeTimedOut.
    Any other failure raises WaitPreconditionError, so a broken probe is never
    read as an absent process.
    """
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=,stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except subprocess.TimeoutExpired as exc:
        raise ProbeTimedOut(
            f"ps did not finish within {timeout_seconds:g} seconds"
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise WaitPreconditionError(f"ps could not observe pid {pid}: {exc}") from exc
    if (
        result.returncode == 1
        and not result.stdout.strip()
        and not result.stderr.strip()
    ):
        return None
    if result.returncode != 0:
        raise WaitPreconditionError(f"ps exited with status {result.returncode}")
    rows = [line for line in result.stdout.splitlines() if line.strip()]
    if len(rows) != 1:
        raise WaitPreconditionError("ps did not return exactly one process row")
    tokens = rows[0].split()
    if len(tokens) != 6:
        raise WaitPreconditionError("ps row had an unexpected shape")
    start = " ".join(tokens[:5])
    if _START_TIME.fullmatch(start) is None:
        raise WaitPreconditionError("ps start time had an unexpected format")
    return start, tokens[5]


class _Deadline:
    """One deadline, started before the first observation of a wait."""

    def __init__(self, seconds: float, clock: Callable[[], float]) -> None:
        self._clock = clock
        self.began = clock()
        self.at = self.began + seconds

    def remaining(self) -> float:
        return self.at - self._clock()

    def elapsed(self) -> float:
        return self._clock() - self.began


def _probe_process_bounded(
    probe: Callable[[int, float], tuple[str, str] | None],
    pid: int,
    deadline: _Deadline,
) -> tuple[str, str] | None:
    """Run one process probe, with ps bounded by the time left on the deadline.

    A ps call cut short by the deadline is a DeadlineReached (a timeout), never an
    absent process. A ps call cut short with time to spare is a broken ps and stays
    a precondition error.
    """
    remaining = deadline.remaining()
    if remaining <= 0:
        raise DeadlineReached("ps not run: the deadline had already passed")
    try:
        return probe(pid, min(PS_TIMEOUT_SECONDS, remaining))
    except ProbeTimedOut as exc:
        if remaining <= PS_TIMEOUT_SECONDS:
            raise DeadlineReached("ps did not answer before the deadline") from exc
        raise WaitPreconditionError(
            f"ps did not answer pid {pid} within {PS_TIMEOUT_SECONDS:g} seconds"
        ) from exc


def _time_left(deadline: _Deadline, cap: float) -> float:
    """The bound for one probe: at most ``cap`` and no more than the time left."""
    remaining = deadline.remaining()
    if remaining <= 0:
        raise DeadlineReached("connect not attempted: the deadline had already passed")
    return min(cap, remaining)


def _poll_until(
    check: Callable[[], tuple[bool, str, dict[str, Any]]],
    *,
    deadline: _Deadline,
    poll_seconds: float,
    sleep: Callable[[float], None],
    observations: int = 0,
    last_seen: str = "",
) -> tuple[bool, str, dict[str, Any], int, float]:
    """Observe until the condition holds or the deadline passes.

    The first observation always happens unless the caller already made one
    (``observations`` and ``last_seen`` say what it saw). No observation starts
    once the deadline has passed. A condition seen after the deadline is not met:
    last_seen then says what was seen, prefixed "observed after the deadline".
    """
    while True:
        if observations > 0 and deadline.remaining() <= 0:
            return False, last_seen, {}, observations, deadline.elapsed()
        try:
            done, seen, outcome = check()
        except DeadlineReached as exc:
            detail = str(exc)
            if last_seen:
                detail = f"{detail} (last answered: {last_seen})"
            return False, detail, {}, observations, deadline.elapsed()
        observations += 1
        remaining = deadline.remaining()
        if done:
            if remaining > 0:
                return True, seen, outcome, observations, deadline.elapsed()
            return (
                False,
                f"observed after the deadline: {seen}",
                {},
                observations,
                deadline.elapsed(),
            )
        last_seen = seen
        if remaining <= 0:
            return False, seen, {}, observations, deadline.elapsed()
        sleep(min(poll_seconds, remaining))


def _common(
    timeout_seconds: float, poll_seconds: float, observations: int, elapsed: float
) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "command": "wait",
        "timeout_seconds": timeout_seconds,
        "poll_seconds": poll_seconds,
        "observations": observations,
        "elapsed_seconds": round(elapsed, 3),
    }


def _process_result(
    mode: str,
    pid: int,
    *,
    timeout_seconds: float,
    poll_seconds: float,
    identity: dict[str, Any],
    met: bool,
    last_seen: str,
    outcome: dict[str, Any],
    observations: int,
    elapsed: float,
) -> dict[str, Any]:
    return {
        **_common(timeout_seconds, poll_seconds, observations, elapsed),
        "event": "process",
        "mode": mode,
        "pid": pid,
        "identity": identity,
        "status": "met" if met else "timeout",
        "met_by": outcome.get("met_by") if met else None,
        "observed": outcome.get("observed") if met else None,
        "last_seen": last_seen,
    }


def wait_process(
    mode: str,
    pid: int,
    *,
    timeout_seconds: float,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    start_time: str | None = None,
    probe: Callable[[int, float], tuple[str, str] | None] = probe_process,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait once for pid to start (mode "start") or end (mode "end").

    Identity is the pid plus its ps start time. The deadline starts before the
    first observation, and every probe is bounded by the time left.

    "end": the pid must be running (not zombie) at first observation, and that
    identity is pinned: ``start_time`` if given, otherwise the start time seen at
    first observation. Ended means the pid is absent, a zombie, or now carries a
    different start time (the pid was reused, so the pinned process is gone).

    "start": the pid must be free at first observation. Started means it is
    present on a later observation. A process that starts and exits between two
    polls is not seen; keep the poll interval short enough for the case.

    A condition seen after the deadline is a timeout, not a met wait.
    """
    if mode not in ("start", "end"):
        raise ValueError("process mode must be start or end")
    normalized_pin = None if start_time is None else " ".join(start_time.split())
    deadline = _Deadline(timeout_seconds, clock)
    try:
        first = _probe_process_bounded(probe, pid, deadline)
    except DeadlineReached as exc:
        return _process_result(
            mode,
            pid,
            timeout_seconds=timeout_seconds,
            poll_seconds=poll_seconds,
            identity={"start_time": normalized_pin, "source": "unobserved"},
            met=False,
            last_seen=str(exc),
            outcome={},
            observations=0,
            elapsed=deadline.elapsed(),
        )
    if mode == "end":
        if first is None or first[1].startswith("Z"):
            raise WaitPreconditionError(
                f"pid {pid} is not running at first observation; refusing to report an end"
            )
        if normalized_pin is not None and first[0] != normalized_pin:
            raise WaitPreconditionError(
                f"pinned start time does not match pid {pid} at first observation; "
                "refusing to report an end"
            )
        identity = {
            "start_time": first[0],
            "source": "argument" if normalized_pin is not None else "first_sight",
        }
        pinned_start = first[0]
        first_seen = f"running since {pinned_start}, state {first[1]}"

        def check() -> tuple[bool, str, dict[str, Any]]:
            observed = _probe_process_bounded(probe, pid, deadline)
            if observed is None:
                return True, "absent", {"met_by": "absent", "observed": None}
            seen = {"start_time": observed[0], "state": observed[1]}
            if observed[0] != pinned_start:
                return True, "replaced", {"met_by": "replaced", "observed": seen}
            if observed[1].startswith("Z"):
                return (
                    True,
                    "exited_unreaped",
                    {
                        "met_by": "exited_unreaped",
                        "observed": seen,
                    },
                )
            return False, f"running since {pinned_start}, state {observed[1]}", {}

    else:
        if first is not None:
            raise WaitPreconditionError(
                f"pid {pid} is already present (state {first[1]}); a start wait "
                "needs a pid that is free at first observation"
            )
        identity = {"start_time": None, "source": "absent_at_first_sight"}
        first_seen = "absent"

        def check() -> tuple[bool, str, dict[str, Any]]:
            observed = _probe_process_bounded(probe, pid, deadline)
            if observed is None:
                return False, "absent", {}
            seen = {"start_time": observed[0], "state": observed[1]}
            return (
                True,
                f"started at {observed[0]}",
                {
                    "met_by": "started",
                    "observed": seen,
                },
            )

    met, last_seen, outcome, observations, elapsed = _poll_until(
        check,
        deadline=deadline,
        poll_seconds=poll_seconds,
        sleep=sleep,
        observations=1,
        last_seen=first_seen,
    )
    return _process_result(
        mode,
        pid,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        identity=identity,
        met=met,
        last_seen=last_seen,
        outcome=outcome,
        observations=observations,
        elapsed=elapsed,
    )


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-standard JSON constant {name}")


def _read_at_most(fd: int, limit: int) -> bytes:
    """Read from fd until end of file or ``limit`` bytes, whichever comes first."""
    chunks: list[bytes] = []
    left = limit
    while left > 0:
        chunk = os.read(fd, min(left, 1024 * 1024))
        if not chunk:
            break
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def _oversize(size: int | None, expect_json: bool) -> tuple[bool, str, dict[str, Any]]:
    """A file over the limit: not parsed under --json; otherwise met without a hash.

    ``size`` is None when the file grew past the limit while it was being read,
    so its size is not known.
    """
    if expect_json:
        return False, "larger than 16 MiB; not parsed", {}
    if size is None:
        return True, "regular file, larger than 16 MiB", {"bytes": None, "sha256": None}
    return True, f"regular file, {size} bytes", {"bytes": size, "sha256": None}


def _observe_file(path: Path, expect_json: bool) -> tuple[bool, str, dict[str, Any]]:
    """Judge one observation of path, through a single file descriptor.

    The file is opened without blocking, so a FIFO is refused rather than waited
    on. fstat on that descriptor decides whether it is a regular file and how big
    it is. At most MAX_FILE_BYTES + 1 bytes are read, and a file over the limit is
    judged by the bytes actually read, so a size seen before the read cannot make
    the read unbounded.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return False, "missing", {}
    except OSError as exc:
        return False, f"open failed: {exc.strerror or exc}", {}
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return False, "exists but is not a regular file", {}
        if info.st_size > MAX_FILE_BYTES:
            return _oversize(info.st_size, expect_json)
        try:
            data = _read_at_most(fd, MAX_FILE_BYTES + 1)
        except OSError as exc:
            return False, f"read failed: {exc.strerror or exc}", {}
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        return _oversize(None, expect_json)
    receipt = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if expect_json:
        try:
            json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            return False, f"not valid JSON yet: {str(exc)[:160]}", {}
        return True, f"valid JSON, {len(data)} bytes", receipt
    return True, f"regular file, {len(data)} bytes", receipt


def wait_file(
    path: str | Path,
    *,
    timeout_seconds: float,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    expect_json: bool = False,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait once for a regular file to exist, optionally as strict JSON.

    With ``expect_json`` a partially written file keeps the wait going. Writers
    should publish by atomic rename; a prefix that is itself valid JSON cannot
    be told apart from a finished file.
    """
    target = Path(path)
    deadline = _Deadline(timeout_seconds, clock)
    met, last_seen, receipt, observations, elapsed = _poll_until(
        lambda: _observe_file(target, expect_json),
        deadline=deadline,
        poll_seconds=poll_seconds,
        sleep=sleep,
    )
    return {
        **_common(timeout_seconds, poll_seconds, observations, elapsed),
        "event": "file",
        "path": str(target),
        "expect_json": expect_json,
        "status": "met" if met else "timeout",
        "last_seen": last_seen,
        "bytes": None,
        "sha256": None,
        **(receipt if met else {}),
        "json": expect_json if met else None,
    }


def connect_loopback(
    port: int, timeout_seconds: float = PORT_CONNECT_TIMEOUT_SECONDS
) -> tuple[bool, str]:
    """Attempt one TCP connection to 127.0.0.1:port and close it without data."""
    try:
        with socket.create_connection((LOOPBACK_HOST, port), timeout=timeout_seconds):
            pass
    except OSError as exc:
        return False, f"connect failed: {exc.strerror or exc}"
    return True, "accepted"


def wait_port(
    port: int,
    *,
    timeout_seconds: float,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    connect: Callable[[int, float], tuple[bool, str]] = connect_loopback,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait once for a TCP listener on 127.0.0.1 to accept a connection.

    Each connect is bounded by the time left on the deadline.
    """
    deadline = _Deadline(timeout_seconds, clock)

    def check() -> tuple[bool, str, dict[str, Any]]:
        bound = _time_left(deadline, PORT_CONNECT_TIMEOUT_SECONDS)
        ok, seen = connect(port, bound)
        return ok, "accepted" if ok else seen, {}

    met, last_seen, _, observations, elapsed = _poll_until(
        check,
        deadline=deadline,
        poll_seconds=poll_seconds,
        sleep=sleep,
    )
    return {
        **_common(timeout_seconds, poll_seconds, observations, elapsed),
        "event": "port",
        "host": LOOPBACK_HOST,
        "port": port,
        "status": "met" if met else "timeout",
        "last_seen": last_seen,
    }


def run_wait(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    """Run the wait selected by parsed CLI arguments.

    Exit codes: 0 condition met; 1 precondition failed (no honest wait possible,
    including an unverifiable process); 3 deadline reached. Usage errors are
    raised as ValueError for the CLI to report with exit 2.
    """
    try:
        if args.action == "process":
            if args.start and args.start_time is not None:
                raise ValueError("--start-time applies only with --end")
            result = wait_process(
                "start" if args.start else "end",
                args.pid,
                timeout_seconds=args.timeout_seconds,
                poll_seconds=args.poll_seconds,
                start_time=args.start_time,
            )
        elif args.action == "file":
            result = wait_file(
                args.path,
                timeout_seconds=args.timeout_seconds,
                poll_seconds=args.poll_seconds,
                expect_json=args.expect_json,
            )
        elif args.action == "port":
            result = wait_port(
                args.port,
                timeout_seconds=args.timeout_seconds,
                poll_seconds=args.poll_seconds,
            )
        else:
            raise ValueError(f"unknown wait action: {args.action}")
    except WaitPreconditionError as exc:
        return {
            "format": FORMAT,
            "command": "wait",
            "status": "error",
            "error": str(exc),
        }, 1
    return result, 0 if result["status"] == "met" else 3
