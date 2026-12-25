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


def probe_process(pid: int) -> tuple[str, str] | None:
    """Return (normalized start time, ps state) for pid, or None when absent.

    Uses only ``ps``. Exit status 1 with no output means no such process. Any
    other failure raises, so a broken probe is never read as an absent process.
    """
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=,stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=PS_TIMEOUT_SECONDS,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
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


def _poll_until(
    check: Callable[[], tuple[bool, str, dict[str, Any]]],
    *,
    timeout_seconds: float,
    poll_seconds: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> tuple[bool, str, dict[str, Any], int, float]:
    """Observe at least once, then sleep until the condition or the deadline."""
    began = clock()
    deadline = began + timeout_seconds
    observations = 0
    while True:
        observations += 1
        done, last_seen, outcome = check()
        now = clock()
        if done:
            return True, last_seen, outcome, observations, now - began
        remaining = deadline - now
        if remaining <= 0:
            return False, last_seen, {}, observations, now - began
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


def wait_process(
    mode: str,
    pid: int,
    *,
    timeout_seconds: float,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    start_time: str | None = None,
    probe: Callable[[int], tuple[str, str] | None] = probe_process,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait once for pid to start (mode "start") or end (mode "end").

    Identity is the pid plus its ps start time.

    "end": the pid must be running (not zombie) at first observation, and that
    identity is pinned: ``start_time`` if given, otherwise the start time seen at
    first observation. Ended means the pid is absent, a zombie, or now carries a
    different start time (the pid was reused, so the pinned process is gone).

    "start": the pid must be free at first observation. Started means it is
    present on a later observation. A process that starts and exits between two
    polls is not seen; keep the poll interval short enough for the case.
    """
    if mode not in ("start", "end"):
        raise ValueError("process mode must be start or end")
    normalized_pin = None if start_time is None else " ".join(start_time.split())
    first = probe(pid)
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

        def check() -> tuple[bool, str, dict[str, Any]]:
            observed = probe(pid)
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

        def check() -> tuple[bool, str, dict[str, Any]]:
            observed = probe(pid)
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
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        clock=clock,
        sleep=sleep,
    )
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


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-standard JSON constant {name}")


def _observe_file(path: Path, expect_json: bool) -> tuple[bool, str, dict[str, Any]]:
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return False, "missing", {}
    except OSError as exc:
        return False, f"stat failed: {exc.strerror or exc}", {}
    if not stat.S_ISREG(info.st_mode):
        return False, "exists but is not a regular file", {}
    if info.st_size > MAX_FILE_BYTES:
        if expect_json:
            return False, "larger than 16 MiB; not parsed", {}
        return (
            True,
            f"regular file, {info.st_size} bytes",
            {
                "bytes": info.st_size,
                "sha256": None,
            },
        )
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return False, "missing", {}
    except OSError as exc:
        return False, f"read failed: {exc.strerror or exc}", {}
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
    met, last_seen, receipt, observations, elapsed = _poll_until(
        lambda: _observe_file(target, expect_json),
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        clock=clock,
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


def connect_loopback(port: int) -> tuple[bool, str]:
    """Attempt one TCP connection to 127.0.0.1:port and close it without data."""
    try:
        with socket.create_connection(
            (LOOPBACK_HOST, port), timeout=PORT_CONNECT_TIMEOUT_SECONDS
        ):
            pass
    except OSError as exc:
        return False, f"connect failed: {exc.strerror or exc}"
    return True, "accepted"


def wait_port(
    port: int,
    *,
    timeout_seconds: float,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    connect: Callable[[int], tuple[bool, str]] = connect_loopback,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait once for a TCP listener on 127.0.0.1 to accept a connection."""

    def check() -> tuple[bool, str, dict[str, Any]]:
        ok, seen = connect(port)
        return ok, "accepted" if ok else seen, {}

    met, last_seen, _, observations, elapsed = _poll_until(
        check,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        clock=clock,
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
