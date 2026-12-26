"""Local ownership records and guarded cleanup for Git worktrees."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

FORMAT = "codex-devtools-worktrees-v1"
RESTORE_RECORDS = "worktree-restore-records.json"
CACHE_DIR_NAMES = frozenset(
    {"__pycache__", ".ruff_cache", ".pytest_cache", ".mypy_cache"}
)
CACHE_FILE_NAMES = frozenset({".DS_Store"})
HINT_GH_TIMEOUT_SECONDS = 5


def registry_path() -> Path:
    override = os.environ.get("CODEX_DEVTOOLS_WORKTREE_REGISTRY")
    if override:
        return Path(override).expanduser().resolve()
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state / "codex-devtools" / "worktrees.json"


def _run(*args: str, cwd: Path | None = None, timeout: float | None = None) -> str:
    if args and args[0] == "git":
        # Never let a read-only inspection refresh (rewrite) the index.
        args = ("git", "--no-optional-locks", *args[1:])
    result = subprocess.run(
        args, cwd=cwd, text=True, capture_output=True, check=False, timeout=timeout
    )
    if result.returncode:
        raise ValueError(
            f"{' '.join(args[:3])} failed: {result.stderr.strip() or result.stdout.strip()}"
        )
    return result.stdout.strip()


def _git_raw(worktree: Path, *args: str) -> str:
    """Run git in a worktree and keep NUL-delimited output unstripped."""
    result = subprocess.run(
        ("git", "--no-optional-locks", "-C", str(worktree), *args),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def _read(path: Path) -> dict:
    if not path.exists():
        return {"format": FORMAT, "entries": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError(f"invalid worktree registry: {path}") from exc
    if (
        not isinstance(data, dict)
        or data.get("format") != FORMAT
        or not isinstance(data.get("entries"), dict)
    ):
        raise ValueError(f"invalid worktree registry schema: {path}")
    for key, entry in data["entries"].items():
        required = (
            "repository",
            "worktree",
            "branch",
            "head",
            "owner_chat",
            "story",
            "plan",
            "pr",
        )
        if (
            not isinstance(key, str)
            or not isinstance(entry, dict)
            or entry.get("worktree") != key
            or any(not isinstance(entry.get(field), str) for field in required)
            or any(not entry[field].strip() for field in required if field != "pr")
            or not isinstance(entry.get("released"), bool)
            or not re.fullmatch(r"[0-9a-f]{40}", entry["head"])
        ):
            raise ValueError(f"invalid worktree registry entry: {key}")
    return data


def _write(path: Path, data: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".worktrees-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.with_suffix(path.suffix + ".lock")).open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _worktrees(repository: Path) -> dict[str, dict]:
    raw = _run("git", "-C", str(repository), "worktree", "list", "--porcelain")
    found = {}
    for index, block in enumerate(raw.split("\n\n")):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value
        if "worktree" in fields:
            fields["primary"] = index == 0
            found[str(Path(fields["worktree"]).resolve())] = fields
    return found


def _identity(repository: Path, worktree: Path) -> tuple[str, str]:
    found = _worktrees(repository).get(str(worktree))
    if not found or "prunable" in found or "locked" in found:
        raise ValueError(
            f"worktree is not available and unlocked in repository: {worktree}"
        )
    if found["primary"]:
        raise ValueError("primary repository checkout cannot be registered")
    branch = found.get("branch", "")
    if not branch.startswith("refs/heads/"):
        raise ValueError("ownership registry requires a named local branch")
    head = _run("git", "-C", str(worktree), "rev-parse", "HEAD")
    return branch.removeprefix("refs/heads/"), head


def _entry(data: dict, worktree: Path, owner_chat: str) -> dict:
    entry = data["entries"].get(str(worktree))
    if not entry:
        raise ValueError(f"worktree is not registered: {worktree}")
    if entry["owner_chat"] != owner_chat:
        raise ValueError(
            "owner chat does not match registry: ask the registered owner's session to finish it"
        )
    return entry


def _new_entry(
    repository: Path,
    worktree: Path,
    branch: str,
    head: str,
    owner_chat: str,
    story: str,
    plan: str,
    pr: str = "",
) -> dict:
    return {
        "repository": str(repository),
        "worktree": str(worktree),
        "branch": branch,
        "head": head,
        "owner_chat": owner_chat,
        "story": story,
        "plan": plan,
        "pr": pr,
        "released": False,
    }


def register(
    repository: Path,
    worktree: Path,
    owner_chat: str,
    story: str,
    plan: str,
    pr: str = "",
) -> dict:
    repository, worktree = repository.resolve(), worktree.resolve()
    if not owner_chat.strip() or not story.strip() or not plan.strip():
        raise ValueError("owner chat, story and plan are required")
    pr_number = _pull_request_number(pr, repository)
    branch, head = _identity(repository, worktree)
    path = registry_path()
    with _locked(path):
        data = _read(path)
        if str(worktree) in data["entries"]:
            raise ValueError(f"worktree is already registered: {worktree}")
        entry = _new_entry(
            repository,
            worktree,
            branch,
            head,
            owner_chat,
            story,
            plan,
            pr_number or "",
        )
        data["entries"][str(worktree)] = entry
        _write(path, data)
    return entry


def start(
    repository: Path,
    worktree: Path,
    branch: str,
    base: str,
    owner_chat: str,
    story: str,
    plan: str,
) -> dict:
    repository, worktree = (
        repository.resolve(),
        worktree.expanduser().resolve(strict=False),
    )
    if worktree.exists():
        raise ValueError(f"worktree path already exists: {worktree}")
    if not owner_chat.strip() or not story.strip() or not plan.strip():
        raise ValueError("owner chat, story and plan are required")
    path = registry_path()
    with _locked(path):
        data = _read(path)
        if str(worktree) in data["entries"]:
            raise ValueError(f"worktree is already registered: {worktree}")
        _run(
            "git",
            "-C",
            str(repository),
            "worktree",
            "add",
            "-b",
            branch,
            str(worktree),
            base,
        )
        try:
            actual_branch, head = _identity(repository, worktree)
            if actual_branch != branch:
                raise ValueError("new worktree branch differs from requested branch")
            entry = _new_entry(
                repository, worktree, branch, head, owner_chat, story, plan
            )
            data["entries"][str(worktree)] = entry
            _write(path, data)
        except (OSError, ValueError):
            _run("git", "-C", str(repository), "worktree", "remove", str(worktree))
            _run("git", "-C", str(repository), "branch", "-D", branch)
            raise
    return entry


def _update_entry(
    data: dict,
    worktree: Path,
    owner_chat: str,
    pr: str | None = None,
    plan: str | None = None,
) -> dict:
    """Apply an update to the in-memory registry; the caller decides on writing."""
    entry = _entry(data, worktree, owner_chat)
    if entry["released"]:
        raise ValueError("released worktree cannot be updated")
    repository = Path(entry["repository"])
    branch, head = _identity(repository, worktree)
    if branch != entry["branch"]:
        raise ValueError("worktree branch changed")
    pr_number = _pull_request_number(pr, repository) if pr is not None else None
    entry["head"] = head
    if pr is not None:
        entry["pr"] = pr_number or ""
    if plan is not None:
        if not plan.strip():
            raise ValueError("plan cannot be empty")
        entry["plan"] = plan
    return entry


def _release_entry(data: dict, worktree: Path, owner_chat: str) -> dict:
    entry = _entry(data, worktree, owner_chat)
    branch, head = _identity(Path(entry["repository"]), worktree)
    if branch != entry["branch"] or head != entry["head"]:
        raise ValueError("worktree changed since last registry update")
    pr_number = _pull_request_number(entry["pr"], Path(entry["repository"]))
    if pr_number is None and _status(worktree):
        raise ValueError("no-PR worktree must be clean before release")
    entry["released"] = True
    return entry


def update(
    worktree: Path, owner_chat: str, pr: str | None = None, plan: str | None = None
) -> dict:
    worktree = worktree.resolve()
    path = registry_path()
    with _locked(path):
        data = _read(path)
        entry = _update_entry(data, worktree, owner_chat, pr, plan)
        _write(path, data)
        return entry.copy()


def release(worktree: Path, owner_chat: str) -> dict:
    worktree = worktree.resolve()
    path = registry_path()
    with _locked(path):
        data = _read(path)
        entry = _release_entry(data, worktree, owner_chat)
        _write(path, data)
        return entry.copy()


def finish(worktree: Path, owner_chat: str, pr: str) -> dict:
    """Record the PR, release and clean up in one step.

    Every guard runs on the in-memory registry first, so a refusal leaves the
    registry file exactly as it was.
    """
    if not pr:
        raise ValueError("a GitHub PR is required to finish a worktree")
    worktree = worktree.resolve()
    path = registry_path()
    with _locked(path):
        data = _read(path)
        _update_entry(data, worktree, owner_chat, pr=pr)
        _release_entry(data, worktree, owner_chat)
        entry, removals, branch, pr_number = _cleanable(data, worktree, owner_chat)
        return _remove_registered(
            path, data, worktree, entry, removals, branch, pr_number
        )


def audit() -> list[dict]:
    data = _read(registry_path())
    result = []
    for entry in data["entries"].values():
        row = entry.copy()
        try:
            branch, head = _identity(Path(entry["repository"]), Path(entry["worktree"]))
            row["present"] = True
            row["head_matches"] = head == entry["head"] and branch == entry["branch"]
            row["clean"] = not _status(Path(entry["worktree"]))
        except ValueError:
            row.update(present=False, head_matches=False, clean=False)
        result.append(row)
    return sorted(result, key=lambda row: row["worktree"])


def _prune_plan(
    entries: dict[str, dict],
) -> tuple[list[dict], dict[str, list[str]], dict[str, str]]:
    """Split registry entries into prune candidates, kept paths by reason, and repository errors.

    An entry is a candidate only when nothing exists at its path and its
    repository's `git worktree list` no longer names that path. Every other
    entry is kept with a reason.
    """
    candidates: list[dict] = []
    kept: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    listed: dict[str, set[str]] = {}
    for worktree, entry in sorted(entries.items()):
        repository = entry["repository"]
        if os.path.lexists(worktree):
            kept.setdefault("directory exists", []).append(worktree)
            continue
        if not Path(repository).is_dir():
            kept.setdefault("repository missing", []).append(worktree)
            continue
        if repository not in listed and repository not in errors:
            try:
                listed[repository] = set(_worktrees(Path(repository)))
            except (OSError, ValueError) as exc:
                errors[repository] = str(exc)
        if repository in errors:
            kept.setdefault("git query failed", []).append(worktree)
        elif str(Path(worktree).resolve()) in listed[repository]:
            kept.setdefault("git still lists worktree", []).append(worktree)
        else:
            candidates.append(
                {
                    "worktree": worktree,
                    "repository": repository,
                    "branch": entry["branch"],
                }
            )
    return candidates, kept, errors


def prune(apply: bool = False) -> dict:
    """Drop registry entries for worktree directories that no longer exist. Dry run unless apply.

    An entry is dropped only when nothing exists at its path and its repository's
    `git worktree list` no longer names it. Branches and files are never touched.
    Apply recomputes the same plan under the registry lock before it writes, so a
    directory recreated after the dry run is kept.
    """
    path = registry_path()
    if apply:
        with _locked(path):
            data = _read(path)
            candidates, kept, errors = _prune_plan(data["entries"])
            for record in candidates:
                data["entries"].pop(record["worktree"], None)
            if candidates:
                _write(path, data)
    else:
        candidates, kept, errors = _prune_plan(_read(path)["entries"])
    removed = [record["worktree"] for record in candidates] if apply else []
    return {
        "mode": "apply" if apply else "dry-run",
        "candidates": {"count": len(candidates), "entries": candidates},
        "removed": {"count": len(removed), "worktrees": removed},
        "kept": {reason: sorted(paths) for reason, paths in sorted(kept.items())},
        "repository_errors": errors,
    }


def _github_repo(repository: Path) -> str:
    remote = _run("git", "-C", str(repository), "remote", "get-url", "origin")
    match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", remote)
    if not match:
        raise ValueError("origin is not a GitHub repository")
    return f"{match.group(1)}/{match.group(2)}"


def _pull_request_number(pr: str, repository: Path) -> str | None:
    """Validate a PR number or same-repository GitHub pull URL."""
    if not isinstance(pr, str):
        raise TypeError("GitHub PR reference must be a string")
    if not pr:
        return None
    if re.fullmatch(r"[1-9][0-9]*", pr):
        return pr
    if pr != pr.strip() or any(character.isspace() for character in pr):
        raise ValueError("invalid GitHub PR reference")
    try:
        parsed = urlsplit(pr)
    except ValueError as exc:
        raise ValueError("invalid GitHub PR reference") from exc
    match = re.fullmatch(
        r"/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)/?",
        parsed.path,
    )
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "github.com"
        or parsed.query
        or parsed.fragment
        or match is None
    ):
        raise ValueError("invalid GitHub PR reference")
    url_repository = f"{match.group(1)}/{match.group(2)}"
    if url_repository.casefold() != _github_repo(repository).casefold():
        raise ValueError("GitHub PR URL repository does not match worktree repository")
    return match.group(3)


def _status(worktree: Path) -> str:
    return _run(
        "git",
        "-C",
        str(worktree),
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--ignored=matching",
    )


def _is_cache_path(relative: PurePosixPath) -> bool:
    return (
        any(part in CACHE_DIR_NAMES for part in relative.parts)
        or relative.name in CACHE_FILE_NAMES
        or relative.suffix == ".pyc"
    )


def _contains_link(directory: Path) -> bool:
    for root, dirs, files in os.walk(directory, followlinks=False):
        if any(os.path.islink(os.path.join(root, name)) for name in (*dirs, *files)):
            return True
    return False


def _cache_plan(worktree: Path) -> tuple[list[Path], list[str]]:
    """Split ignored cache entries (deletable) from anything that blocks cleanup."""
    removals: list[Path] = []
    blockers: list[str] = []
    raw = _git_raw(
        worktree,
        "status",
        "--porcelain",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
    )
    for item in filter(None, raw.split("\0")):
        if not item.startswith("!! "):
            blockers.append(item)
            continue
        relative = PurePosixPath(item[3:].rstrip("/"))
        target = worktree / relative
        if (
            target.is_symlink()
            or not _is_cache_path(relative)
            or (target.is_dir() and _contains_link(target))
        ):
            blockers.append(item)
        else:
            removals.append(target)
    return removals, blockers


def _delete_caches(removals: list[Path]) -> None:
    for target in removals:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()


def _cleanable(
    data: dict, worktree: Path, owner_chat: str
) -> tuple[dict, list[Path], str, str]:
    entry = _entry(data, worktree, owner_chat)
    if entry["released"] is not True:
        raise ValueError("owner has not released worktree")
    repository = Path(entry["repository"])
    branch, head = _identity(repository, worktree)
    if branch != entry["branch"] or head != entry["head"]:
        raise ValueError("worktree branch or head changed since release")
    removals, blockers = _cache_plan(worktree)
    if blockers:
        raise ValueError(
            "worktree has tracked or untracked changes: " + "; ".join(blockers[:5])
        )
    pr_number = _pull_request_number(entry["pr"], repository)
    if pr_number is None:
        raise ValueError("a GitHub PR is required for cleanup")
    review = json.loads(
        _run(
            "gh",
            "pr",
            "view",
            pr_number,
            "--repo",
            _github_repo(repository),
            "--json",
            "state,headRefOid",
        )
    )
    if review.get("state") != "MERGED" or review.get("headRefOid") != head:
        raise ValueError("PR is not merged at this exact worktree head")
    return entry, removals, branch, pr_number


def _remove_registered(
    path: Path,
    data: dict,
    worktree: Path,
    entry: dict,
    removals: list[Path],
    branch: str,
    pr_number: str,
) -> dict:
    """Delete only cache entries, then remove the worktree without --force."""
    repository = entry["repository"]
    _delete_caches(removals)
    _run("git", "-C", repository, "worktree", "remove", str(worktree))
    _run("git", "-C", repository, "branch", "-D", branch)
    del data["entries"][str(worktree)]
    _write(path, data)
    return {
        "removed_worktree": str(worktree),
        "removed_branch": branch,
        "merged_pr": pr_number,
        "head": entry["head"],
    }


def cleanup(worktree: Path, owner_chat: str) -> dict:
    worktree = worktree.resolve()
    path = registry_path()
    with _locked(path):
        data = _read(path)
        entry, removals, branch, pr_number = _cleanable(data, worktree, owner_chat)
        return _remove_registered(
            path, data, worktree, entry, removals, branch, pr_number
        )


def _open_files(worktree: Path) -> list[str] | None:
    """Open files under a worktree, from other processes; None when unsure.

    macOS lsof exits 1 even when it lists files, so any listed file counts
    whatever the exit code. Nothing listed is trusted only from exit 0 or 1 with
    empty stderr. This process and its lsof child never count: an inherited cwd
    inside the worktree would otherwise show as use.
    """
    try:
        result = subprocess.run(
            ["lsof", "-Fpn", "+D", os.path.realpath(worktree)],
            capture_output=True,
            text=True,
            check=False,
            cwd=os.sep,
        )
    except OSError:
        return None
    own = str(os.getpid())
    listed: list[str] = []
    owner = ""
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            owner = line[1:]
        elif line.startswith("n") and owner != own:
            listed.append(line[1:])
    if listed:
        return listed
    if result.returncode in (0, 1) and not result.stderr.strip():
        if result.stdout.strip() and not any(
            line.startswith("n") for line in result.stdout.splitlines()
        ):
            return None  # output with no file names is not an empty answer
        return []
    return None


def _newest_mtime(worktree: Path) -> float:
    """Newest mtime of worktree files and of its HEAD reflog (no rewrites).

    The git index is ignored: git rewrites it on ordinary read commands.
    """
    newest = worktree.lstat().st_mtime
    for root, dirs, files in os.walk(worktree):
        for name in (*dirs, *files):
            newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
    reflog = worktree / _run(
        "git", "-C", str(worktree), "rev-parse", "--git-path", "logs/HEAD"
    )
    if not os.path.lexists(reflog):
        reflog = worktree / _run(
            "git", "-C", str(worktree), "rev-parse", "--git-path", "HEAD"
        )
    return max(newest, reflog.lstat().st_mtime)


def _link_targets(worktree: Path) -> set[str]:
    targets: set[str] = set()
    for root, dirs, files in os.walk(worktree):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in (*dirs, *files):
            full = os.path.join(root, name)
            if os.path.islink(full):
                targets.add(os.path.realpath(full))
    return targets


def _merged_heads(repository: Path, timeout: float | None = None) -> dict[str, str]:
    """Map each merged PR's head commit to its PR number (one GitHub repository)."""
    command = (
        "gh",
        "pr",
        "list",
        "--repo",
        _github_repo(repository),
        "--state",
        "merged",
        "--limit",
        "20000",
        "--json",
        "number,headRefOid",
    )
    # Only pass a timeout when asked, so plain calls keep their original shape.
    rows = json.loads(
        _run(*command) if timeout is None else _run(*command, timeout=timeout)
    )
    heads: dict[str, str] = {}
    for row in rows:
        head = row["headRefOid"]
        if re.fullmatch(r"[0-9a-f]{40}", head):
            heads.setdefault(head, str(row["number"]))
    return heads


def _default_branch(repository: Path) -> str:
    """Default branch name of the repository's GitHub repository."""
    info = json.loads(
        _run(
            "gh",
            "repo",
            "view",
            _github_repo(repository),
            "--json",
            "defaultBranchRef",
        )
    )
    return str(info["defaultBranchRef"]["name"])


def _assess(
    repository: str, path: str, fields: dict, entry: dict | None, ctx: dict
) -> tuple[str | None, dict, list[Path]]:
    """Return (keep reason or None when removable, record, cache removals)."""
    record = {
        "repository": repository,
        "path": path,
        "branch": fields.get("branch", "").removeprefix("refs/heads/"),
        "head": fields.get("HEAD", ""),
        "owner": entry["owner_chat"] if entry else "",
        "pr": entry["pr"] if entry else "",
        "merged_pr": None,
    }

    def keep(reason: str) -> tuple[str, dict, list[Path]]:
        return reason, record, []

    if fields.get("primary"):
        return keep("main checkout")
    if "locked" in fields or "prunable" in fields:
        return keep("locked or prunable")
    if "detached" in fields or "branch" not in fields:
        return keep("detached")
    default = ctx["default_branch"]
    if isinstance(default, Exception):
        return keep("gh query failed")
    if record["branch"] == default:
        return keep("default branch")
    heads = ctx["merged"]
    if isinstance(heads, Exception):
        return keep("gh query failed")
    number = heads.get(record["head"])
    if number is None:
        return keep("no-PR" if entry is not None and not entry["pr"] else "unmerged")
    record["merged_pr"] = number
    if ctx["mtime"] is None:
        return keep("idle time unknown")
    if ctx["now"] - ctx["mtime"] < ctx["idle_days"] * 86400:
        return keep("recently used")
    worktree = Path(path)
    try:
        removals, blockers = _cache_plan(worktree)
    except ValueError:
        return keep("dirty")
    if blockers:
        return keep("dirty")
    open_files = _open_files(worktree)
    if open_files is None:
        return keep("open-files check unavailable")
    if open_files:
        return keep("open files")
    real = os.path.realpath(path)
    for source, targets in ctx["links"].items():
        if source != path and any(
            target == real or target.startswith(real + os.sep) for target in targets
        ):
            return keep("link target")
    return None, record, removals


def _append_restore_record(record: dict) -> None:
    path = registry_path().with_name(RESTORE_RECORDS)
    with _locked(registry_path()):
        records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        records.append(record)
        _write(path, records)


def merged_owner_hint(owner_chat: str, created: Path) -> str | None:
    """Stderr hint: merged worktrees of this owner that a sweep would remove.

    Counts registered worktrees of the owner (except `created`) whose branch head
    is a merged PR head, one gh query per repository. Any failure returns None.
    """
    try:
        created_key = str(created.expanduser().resolve(strict=False))
        entries = _read(registry_path())["entries"]
        groups: dict[str, list[str]] = {}
        for path, entry in entries.items():
            if entry["owner_chat"] == owner_chat and path != created_key:
                groups.setdefault(entry["repository"], []).append(path)
        count = 0
        for repository, paths in groups.items():
            heads = _merged_heads(Path(repository), timeout=HINT_GH_TIMEOUT_SECONDS)
            for path in paths:
                try:
                    _, head = _identity(Path(repository), Path(path))
                except ValueError:
                    continue
                if head in heads:
                    count += 1
        if not count:
            return None
        return (
            f"{count} merged worktrees of this owner are not removed; "
            f"review them with: python3 -m codex_devtools worktree sweep --owner "
            f"{shlex.quote(owner_chat)}"
        )
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        # a hint must never fail or block worktree start
        return None


def _recheck_and_remove(record: dict, shared: dict, idle_days: float) -> str:
    """Re-run the live checks immediately before removal.

    Link targets, merged PR heads and default branches come from the sweep
    snapshot in `shared`; they are not queried again for each candidate.
    """
    repository, path = record["repository"], record["path"]
    entries = _read(registry_path())["entries"]
    try:
        found = _worktrees(Path(repository))
    except ValueError:
        return "repository unavailable"
    fields = found.get(path)
    if fields is None:
        return "worktree gone"
    try:
        mtime: float | None = _newest_mtime(Path(path))
    except (OSError, ValueError):
        mtime = None
    reason, fresh, removals = _assess(
        repository,
        path,
        fields,
        entries.get(path),
        {
            "now": time.time(),
            "idle_days": idle_days,
            "mtime": mtime,
            "merged": shared["merged"][repository],
            "default_branch": shared["default"][repository],
            "links": shared["links"],
        },
    )
    if reason:
        return reason
    if fresh["head"] != record["head"] or fresh["branch"] != record["branch"]:
        return "head or branch changed"
    _append_restore_record(
        {
            "repository": repository,
            "path": path,
            "branch": record["branch"],
            "head": record["head"],
            "owner": record["owner"],
            "pr": record["merged_pr"],
        }
    )
    try:
        _delete_caches(removals)
        _run("git", "-C", repository, "worktree", "remove", path)
    except (OSError, ValueError) as exc:
        return f"remove failed: {exc}"
    return "removed"


def _delete_branch(repository: str, record: dict, default: object) -> str:
    """Delete a removed worktree's local branch if it still sits at the merged head.

    `update-ref -d` with an old value is atomic: git refuses if the branch moved.
    Returns "deleted" or the reason the branch is kept.
    """
    branch = record["branch"]
    if isinstance(default, Exception) or branch == default:
        return "default branch"
    try:
        for fields in _worktrees(Path(repository)).values():
            if fields.get("branch") == f"refs/heads/{branch}":
                return "checked out in another worktree"
        _run(
            "git",
            "-C",
            repository,
            "update-ref",
            "-d",
            f"refs/heads/{branch}",
            record["head"],
        )
    except ValueError as exc:
        return f"not deleted: {exc}"
    return "deleted"


def _drop_registry_entries(paths: list[str]) -> None:
    if not paths:
        return
    path = registry_path()
    with _locked(path):
        data = _read(path)
        for worktree in paths:
            data["entries"].pop(worktree, None)
        _write(path, data)


APPROVED_KEYS = frozenset({"worktree", "branch", "head"})


def load_approved(path: Path) -> object:
    """Read an approved list file for `sweep --apply`. `sweep` validates the contents."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read approved list {path}: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"approved list {path} is not valid JSON: {exc}") from exc


def _approved_by_path(approved: object) -> dict[str, dict]:
    """Validate an approved list and index it by normalized worktree path.

    The format is a JSON list of objects, each with exactly the keys `worktree`
    (absolute path), `branch` and `head` (non-empty strings), as in a dry run's
    `removable.entries`. Any fault raises before anything is removed.
    """
    if not isinstance(approved, list):
        raise ValueError("approved list must be a JSON list of entries")  # noqa: TRY004 -- malformed input is a ValueError for the CLI, not a type bug
    by_path: dict[str, dict] = {}
    for index, entry in enumerate(approved):
        if not isinstance(entry, dict) or set(entry) != APPROVED_KEYS:
            raise ValueError(
                f"approved entry {index} must have exactly the keys "
                "worktree, branch, head"
            )
        for key in ("worktree", "branch", "head"):
            if not isinstance(entry[key], str) or not entry[key].strip():
                raise ValueError(
                    f"approved entry {index}: {key} must be a non-empty string"
                )
        if not Path(entry["worktree"]).is_absolute():
            raise ValueError(
                f"approved entry {index}: worktree must be an absolute path"
            )
        path = str(Path(entry["worktree"]).resolve(strict=False))
        if path in by_path:
            raise ValueError(f"approved list names {path} more than once")
        by_path[path] = {"branch": entry["branch"], "head": entry["head"]}
    return by_path


def _match_approved(
    approved: dict[str, dict],
    candidates: list[dict],
    kept: dict[str, list[dict]],
    found: dict,
) -> tuple[list[dict], dict]:
    """Split candidates by the approved list and report what the list does not cover.

    Only a candidate listed with its current branch and head is removable. Every
    other candidate, and every listed entry that is not a matching candidate, is
    reported by name with a reason; none of them is removed.
    """
    candidate_paths = {record["path"] for record in candidates}
    kept_reasons = {
        record["path"]: reason for reason, records in kept.items() for record in records
    }
    applicable: list[dict] = []
    not_in_list: list[str] = []
    changed: list[dict] = []
    for record in candidates:
        entry = approved.get(record["path"])
        if entry is None:
            not_in_list.append(record["path"])
        elif entry["branch"] != record["branch"] or entry["head"] != record["head"]:
            changed.append(
                {
                    "worktree": record["path"],
                    "approved_branch": entry["branch"],
                    "approved_head": entry["head"],
                    "branch": record["branch"],
                    "head": record["head"],
                }
            )
        else:
            applicable.append(record)
    stale: list[dict] = []
    for path in approved:
        if path in candidate_paths:
            continue
        if path in kept_reasons:
            reason = f"kept: {kept_reasons[path]}"
        elif path in found:
            reason = "not a candidate"
        else:
            reason = "does not exist"
        stale.append({"worktree": path, "reason": reason})
    report = {
        "not_in_list": {
            "reason": "candidate is not in the approved list",
            "count": len(not_in_list),
            "worktrees": not_in_list,
        },
        "head_or_branch_changed": {
            "reason": "approved branch or head no longer matches",
            "count": len(changed),
            "entries": changed,
        },
        "not_candidate": {
            "reason": "approved entry is no longer a candidate or does not exist",
            "count": len(stale),
            "entries": stale,
        },
    }
    return applicable, report


def sweep(
    apply: bool = False,
    idle_days: float | None = None,
    owners: Iterable[str] = (),
    worktree_paths: Iterable[Path | str] = (),
    approved: object | None = None,
) -> dict:
    """Remove merged, clean, idle worktrees of registry repositories. Dry run unless apply.

    `owners` and `worktree_paths` (each optional) restrict candidates to registered
    worktrees of those owners and/or those paths; both must match when given. With
    either given, idle_days defaults to 0; otherwise to 3. Every other guard applies.
    `approved` (a list as read by `load_approved`) is required with apply, and only
    candidates listed with their current path, branch and head are removed; the rest
    are reported under `approval`. A dry run validates a given list and ignores it.
    Each removal first writes a restore record, then removes the worktree, then
    deletes its local branch only if the branch still points at the merged head and
    no other worktree has it checked out. Branches that stay are reported.
    """
    if apply and approved is None:
        raise ValueError(
            "sweep --apply requires an approved list (--approved FILE); "
            "run the dry run and approve its entries first"
        )
    approved_by_path = None if approved is None else _approved_by_path(approved)
    owner_scope = set(owners)
    if any(not owner.strip() for owner in owner_scope):
        raise ValueError("owner must not be blank")
    path_scope = {
        str(Path(path).expanduser().resolve(strict=False)) for path in worktree_paths
    }
    scoped = bool(owner_scope or path_scope)
    if idle_days is None:
        idle_days = 0.0 if scoped else 3.0
    if idle_days < 0:
        raise ValueError("idle days cannot be negative")
    now = time.time()
    entries = _read(registry_path())["entries"]
    repositories = sorted(
        {str(Path(entry["repository"]).resolve()) for entry in entries.values()}
    )
    snapshot: dict[str, tuple[str, dict, float | None]] = {}
    errors: dict[str, str] = {}
    for repository in repositories:
        try:
            found = _worktrees(Path(repository))
        except ValueError as exc:
            errors[repository] = str(exc)
            continue
        for path, fields in found.items():
            try:
                # Measured before any other command touches this worktree.
                mtime = None if fields.get("primary") else _newest_mtime(Path(path))
            except (OSError, ValueError):
                mtime = None
            snapshot[path] = (repository, fields, mtime)
    # Once per run: link targets of every worktree, and per repository the
    # merged PR heads and default branch. Each recheck reuses these.
    links = {path: _link_targets(Path(path)) for path in snapshot}
    merged: dict[str, dict[str, str] | Exception] = {}
    default: dict[str, str | Exception] = {}
    for repository in {repo for repo, _, _ in snapshot.values()}:
        try:
            merged[repository] = _merged_heads(Path(repository))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            merged[repository] = exc  # any query failure keeps the worktree
        try:
            default[repository] = _default_branch(Path(repository))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            default[repository] = exc  # any query failure keeps the worktree
    shared = {"links": links, "merged": merged, "default": default}
    kept: dict[str, list[dict]] = {}
    candidates: list[dict] = []
    for path, (repository, fields, mtime) in snapshot.items():
        if scoped:
            entry = entries.get(path)
            if entry is None:
                continue
            if owner_scope and entry["owner_chat"] not in owner_scope:
                continue
            if path_scope and path not in path_scope:
                continue
        ctx = {
            "now": now,
            "idle_days": idle_days,
            "mtime": mtime,
            "merged": merged[repository],
            "default_branch": default[repository],
            "links": links,
        }
        reason, record, _ = _assess(repository, path, fields, entries.get(path), ctx)
        if reason:
            kept.setdefault(reason, []).append(record)
        else:
            candidates.append(record)
    removed: list[str] = []
    skipped: dict[str, list[str]] = {}
    branches_deleted: list[str] = []
    branches_kept: dict[str, list[str]] = {}
    approval = None
    if apply:
        applicable, approval = _match_approved(
            approved_by_path or {}, candidates, kept, snapshot
        )
        for record in applicable:
            outcome = _recheck_and_remove(record, shared, idle_days)
            if outcome == "removed":
                removed.append(record["path"])
                links.pop(record["path"], None)  # a removed worktree links nothing
                # Only after the worktree and its restore record are in place.
                status = _delete_branch(
                    record["repository"],
                    record,
                    shared["default"][record["repository"]],
                )
                if status == "deleted":
                    branches_deleted.append(record["branch"])
                else:
                    branches_kept.setdefault(status, []).append(record["branch"])
            else:
                skipped.setdefault(outcome, []).append(record["path"])
        _drop_registry_entries(removed)
    return {
        "mode": "apply" if apply else "dry-run",
        "idle_days": idle_days,
        "scope": {"owners": sorted(owner_scope), "worktrees": sorted(path_scope)},
        "repository_errors": errors,
        "removable": {
            "count": len(candidates),
            "worktrees": [record["path"] for record in candidates],
            # the approved-list format: copy the entries you approve into a file
            "entries": [
                {
                    "worktree": record["path"],
                    "branch": record["branch"],
                    "head": record["head"],
                }
                for record in candidates
            ],
        },
        "approval": approval,
        "removed": {"count": len(removed), "worktrees": removed},
        "branches_deleted": {
            "count": len(branches_deleted),
            "branches": branches_deleted,
        },
        "branches_not_deleted": {
            reason: {"count": len(names), "branches": names}
            for reason, names in sorted(branches_kept.items())
        },
        "skipped_at_recheck": {
            reason: {"count": len(paths), "worktrees": paths}
            for reason, paths in sorted(skipped.items())
        },
        "kept": {
            reason: {
                "count": len(records),
                "worktrees": [record["path"] for record in records],
            }
            for reason, records in sorted(kept.items())
        },
    }
