"""Read-only one-line PR state: lifecycle, head, mergeability, checks, threads.

Every query fails closed. A PR whose state, checks, or review threads cannot be
read completely is reported as an error line, never as a clean or zero count.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from .pr_readiness import (
    CHECK_FIELDS,
    MAX_ITEMS,
    REPOSITORY,
    _check_result,
    _closed,
    _decode_gh_json,
    _digest,
    _read_review_threads,
)

VIEW_FIELDS = ("number", "state", "isDraft", "headRefOid", "mergeable")
PR_STATES = ("OPEN", "CLOSED", "MERGED")
MERGEABLE_VALUES = ("MERGEABLE", "CONFLICTING", "UNKNOWN")
CHECKS_EXIT_CODES = (0, 1, 8)  # 8 = pending; 1 = failing checks or gh error


def _gh(argv: list[str], label: str, timeout: int = 20) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"{label} unavailable: {type(exc).__name__}") from exc


def _validated_repository(value: str) -> str:
    if not isinstance(value, str) or not REPOSITORY.fullmatch(value):
        raise ValueError("--repo must be owner/name")
    return value


def current_repository() -> str:
    completed = _gh(["gh", "repo", "view", "--json", "nameWithOwner"], "gh repo view")
    if completed.returncode:
        raise ValueError("current repository unavailable; pass -R owner/name")
    payload = _decode_gh_json(completed.stdout, "gh repo view")
    value = _closed(payload, {"nameWithOwner"}, "gh repo view response")
    return _validated_repository(value["nameWithOwner"])


def _read_view(repository: str, number: int) -> dict[str, Any]:
    if type(number) is not int or not 1 <= number <= 2**31 - 1:
        raise ValueError("PR number must be a positive bounded integer")
    completed = _gh(
        [
            "gh",
            "pr",
            "view",
            str(number),
            "--repo",
            repository,
            "--json",
            ",".join(VIEW_FIELDS),
        ],
        "gh pr view",
    )
    if completed.returncode:
        raise ValueError(f"gh pr view exited {completed.returncode}; PR state unknown")
    payload = _closed(
        _decode_gh_json(completed.stdout, "gh pr view"),
        set(VIEW_FIELDS),
        "gh pr view response",
    )
    if type(payload["number"]) is not int or payload["number"] != number:
        raise ValueError("GitHub PR number differs from request")
    if payload["state"] not in PR_STATES:
        raise ValueError("GitHub PR state is unknown")
    if type(payload["isDraft"]) is not bool:
        raise ValueError("GitHub isDraft must be boolean")
    if payload["mergeable"] not in MERGEABLE_VALUES:
        raise ValueError("GitHub mergeable value is unknown")
    head = _digest(payload["headRefOid"], "GitHub headRefOid", short=True)
    if payload["state"] != "OPEN":
        state = payload["state"].lower()
    else:
        state = "draft" if payload["isDraft"] else "open"
    return {
        "state": state,
        "head_sha": head,
        "mergeable": payload["mergeable"],
    }


def _read_checks(repository: str, number: int) -> dict[str, Any]:
    completed = _gh(
        [
            "gh",
            "pr",
            "checks",
            str(number),
            "--repo",
            repository,
            "--json",
            ",".join(CHECK_FIELDS),
        ],
        "gh pr checks",
    )
    if completed.returncode not in CHECKS_EXIT_CODES:
        raise ValueError(
            f"gh pr checks exited {completed.returncode}; check state unknown"
        )
    try:
        payload = _decode_gh_json(completed.stdout, "gh pr checks")
    except ValueError:
        # gh prints "no checks" as text with exit 1 and no JSON. Any other
        # non-JSON output is an unknown state, not an empty one.
        if (
            completed.returncode == 1
            and not completed.stdout.strip()
            and "no checks" in completed.stderr.lower()
        ):
            payload = []
        else:
            raise ValueError(
                "gh pr checks returned no usable JSON; check state unknown"
            )
    if not isinstance(payload, list) or len(payload) > MAX_ITEMS:
        raise ValueError("check list is malformed or reached the item bound")
    rows = [_check_result(row, index) for index, row in enumerate(payload)]
    counts = {"pass": 0, "fail": 0, "pending": 0, "other": 0}
    failing: list[str] = []
    for row in rows:
        bucket = row["bucket"]
        if bucket == "pass":
            counts["pass"] += 1
        elif bucket == "fail":
            counts["fail"] += 1
            failing.append(row["name"])
        elif bucket == "pending":
            counts["pending"] += 1
        else:
            counts["other"] += 1
    return {"total": len(rows), **counts, "failing": failing}


def _read_unresolved(repository: str, number: int, head_sha: str) -> dict[str, Any]:
    result = _read_review_threads(repository, number)
    if result["status"] == "unknown" or not result["complete"]:
        raise ValueError(f"review threads unknown: {result['reason']}")
    if result["head_sha"] != head_sha:
        raise ValueError("PR head changed during read; rerun")
    return {"count": len(result["unresolved_ids"])}


def summarize(repository: str, number: int) -> dict[str, Any]:
    view = _read_view(repository, number)
    checks = _read_checks(repository, number)
    threads = _read_unresolved(repository, number, view["head_sha"])
    return {
        "number": number,
        "repository": repository,
        "state": view["state"],
        "head_sha": view["head_sha"],
        "mergeable": view["mergeable"],
        "checks": checks,
        "unresolved_threads": threads["count"],
        "error": None,
    }


def read_states(numbers: list[int], repository: str | None) -> list[dict[str, Any]]:
    try:
        repo = (
            _validated_repository(repository)
            if repository is not None
            else current_repository()
        )
    except (TypeError, ValueError) as exc:
        return [{"number": n, "repository": "", "error": str(exc)} for n in numbers]
    results: list[dict[str, Any]] = []
    for number in numbers:
        try:
            results.append(summarize(repo, number))
        except (TypeError, ValueError) as exc:
            results.append({"number": number, "repository": repo, "error": str(exc)})
    return results


def format_line(result: dict[str, Any]) -> str:
    if result["error"] is not None:
        return f"#{result['number']} error: {result['error']}"
    checks = result["checks"]
    if checks["total"] == 0:
        checks_text = "checks: no checks"
    else:
        checks_text = (
            f"checks: pass={checks['pass']} fail={checks['fail']} "
            f"pending={checks['pending']} other={checks['other']}"
        )
        if checks["failing"]:
            names = ", ".join(
                json.dumps(name, ensure_ascii=False) for name in checks["failing"]
            )
            checks_text += f" failing=[{names}]"
    return (
        f"#{result['number']} {result['state']} head={result['head_sha'][:12]} "
        f"mergeable={result['mergeable']} {checks_text} "
        f"unresolved_threads={result['unresolved_threads']}"
    )


def run(numbers: list[int], repository: str | None, as_json: bool) -> int:
    results = read_states(numbers, repository)
    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for result in results:
            print(format_line(result))
    return 2 if any(result["error"] is not None for result in results) else 0
