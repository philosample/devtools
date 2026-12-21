"""Guarded one-shot placement of one pinned AMXD into one verified Live track."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Any

FORMAT = "codex-devtools-live-amxd-placement-v1"
FINDER_GENERATION_SOURCE = "sysctl-kern-proc-pid-starttime-v1"
APPROVAL_NS = 90_000_000_000
SCRIPT = Path(__file__).with_name("live_amxd_placement.swift")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return value


def _private_json(path: Path, limit: int = 1_000_000) -> tuple[dict[str, Any], bytes]:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or st.st_mode & 0o077
            or st.st_size > limit
        ):
            raise ValueError(
                "private receipt ownership, mode, links, or size is unsafe"
            )
        data = os.read(fd, limit + 1)
        after = os.fstat(fd)
        here = path.lstat()
        if (
            len(data) != st.st_size
            or (st.st_dev, st.st_ino) != (after.st_dev, after.st_ino)
            or (st.st_dev, st.st_ino) != (here.st_dev, here.st_ino)
            or st.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError("receipt changed while read")
        result = json.loads(data)
    finally:
        os.close(fd)
    if not isinstance(result, dict):
        raise TypeError("receipt must be a JSON object")
    return result, data


def _no_link_path(path: Path) -> bool:
    current = path
    while current != current.parent:
        if current.is_symlink():
            return False
        current = current.parent
    return True


def _write_once(path: Path, value: dict[str, Any]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(
            (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
        )
        stream.flush()
        os.fsync(stream.fileno())


def _run_adapter(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action not in {"prepare", "dispatch"} or not SCRIPT.is_file():
        raise ValueError("fixed placement adapter is unavailable")
    try:
        proc = subprocess.run(
            ["/usr/bin/swift", str(SCRIPT), action],
            input=json.dumps(payload, sort_keys=True),
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"fixed adapter failed or timed out: {error}") from error
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise ValueError(
            "fixed adapter returned invalid JSON; dispatch may be unknown"
        ) from error
    if not isinstance(result, dict):
        raise TypeError("fixed adapter returned a non-object receipt")
    if result.get("status") == "refused":
        return result
    expected = {"ready"} if action == "prepare" else {"posted", "unknown"}
    if proc.returncode != 0 or result.get("status") not in expected:
        raise ValueError(str(result.get("reason", "adapter refused")))
    return result


def _validate_sample(sample: dict[str, Any], pins: dict[str, Any]) -> None:
    identity = sample.get("identity")
    geometry = sample.get("geometry")
    if not isinstance(identity, dict) or not isinstance(geometry, dict):
        raise TypeError("adapter identity or geometry is missing")
    if identity.get("finder_generation_source") != FINDER_GENERATION_SOURCE:
        raise ValueError("Finder generation source is missing or unsupported")
    for key, pin in (
        ("live_pid", "live_pid"),
        ("live_generation_us", "live_generation_us"),
        ("finder_pid", "finder_pid"),
        ("finder_window_id", "finder_window_id"),
        ("track_ordinal_one_based", "track_ordinal_one_based"),
        ("track_title", "track_title"),
        ("track_count", "track_count"),
    ):
        if (
            key.endswith(("pid", "generation_us", "ordinal_one_based", "count"))
            and type(identity.get(key)) is not int
        ):
            raise ValueError(
                f"adapter {key} must be an integer, not a boolean or coercible value"
            )
        if identity.get(key) != pins[pin]:
            raise ValueError(f"adapter {key} does not match explicit pin")
    for key in ("finder_generation_us", "live_window_id"):
        if type(identity.get(key)) is not int or identity[key] <= 0:
            raise ValueError(f"adapter {key} is missing")
    for key in (
        "device_detail_empty",
        "source_row_fully_visible",
        "focus_idle_clear",
        "stopped",
        "input_routing_verified",
    ):
        if identity.get(key) is not True:
            raise ValueError(f"adapter did not verify {key}")
    if identity.get("sample_rate_hz") != 44100:
        raise ValueError("adapter did not verify 44.1 kHz")
    if type(identity.get("arm_off_current")) is not bool:
        raise ValueError("adapter arm state must be explicit boolean")
    if not identity["arm_off_current"] and not pins.get("arm_evidence_path"):
        raise ValueError(
            "hidden current arm state requires independently pinned evidence"
        )
    for name in ("live_pixels_sha256", "finder_pixels_sha256"):
        _digest(sample.get(name), name)
    names = (
        "source_row",
        "source_label",
        "source_viewport",
        "source_window",
        "source_display",
        "target_detail",
        "target_window",
    )
    for name in names:
        rect = geometry.get(name)
        if (
            not isinstance(rect, dict)
            or any(
                type(rect.get(k)) not in (int, float) or not math.isfinite(rect[k])
                for k in ("x", "y", "width", "height")
            )
            or rect["width"] <= 0
            or rect["height"] <= 0
        ):
            raise ValueError(f"adapter {name} geometry is malformed")
    row = geometry["source_row"]
    label = geometry["source_label"]
    if (
        label["x"] < row["x"]
        or label["y"] < row["y"]
        or label["x"] + label["width"] > row["x"] + row["width"]
        or label["y"] + label["height"] > row["y"] + row["height"]
    ):
        raise ValueError("source label lies outside the full selected row envelope")
    for name in ("source_viewport", "source_window", "source_display"):
        outer = geometry[name]
        if (
            row["x"] < outer["x"] + 12
            or row["y"] < outer["y"] + 12
            or row["x"] + row["width"] > outer["x"] + outer["width"] - 12
            or row["y"] + row["height"] > outer["y"] + outer["height"] - 12
        ):
            raise ValueError("complete source row lacks a 12-point margin")
    target, window = geometry["target_detail"], geometry["target_window"]
    if (
        target["x"] < window["x"]
        or target["y"] < window["y"]
        or target["x"] + target["width"] > window["x"] + window["width"]
        or target["y"] + target["height"] > window["y"] + window["height"]
    ):
        raise ValueError("target detail is outside its Live window")


def _pins(args: dict[str, Any]) -> dict[str, Any]:
    required = (
        "live_pid",
        "live_generation_us",
        "set_path",
        "set_sha256",
        "artifact_path",
        "package_sha256",
        "files",
        "finder_pid",
        "finder_window_id",
        "track_ordinal_one_based",
        "track_title",
        "track_count",
    )
    if any(k not in args for k in required):
        raise ValueError("required identity pin is missing")
    for name in (
        "live_pid",
        "live_generation_us",
        "finder_pid",
        "finder_window_id",
        "track_ordinal_one_based",
        "track_count",
    ):
        if type(args[name]) is not int or args[name] <= 0:
            raise ValueError(f"{name} must be a positive integer")
    for name in ("set_path", "artifact_path", "track_title"):
        if not isinstance(args[name], str) or not args[name] or "\x00" in args[name]:
            raise ValueError(f"{name} is malformed")
    for name in ("set_sha256", "package_sha256"):
        _digest(args[name], name)
    artifact = Path(args["artifact_path"])
    if (
        not artifact.is_absolute()
        or os.path.normpath(str(artifact)) != str(artifact)
        or artifact.suffix.lower() != ".amxd"
        or not _no_link_path(artifact)
    ):
        raise ValueError("artifact must be an absolute AMXD path")
    if (
        artifact.is_symlink()
        or not artifact.is_file()
        or _sha(artifact.read_bytes()) != args["package_sha256"]
    ):
        raise ValueError("AMXD bytes or path do not match the pin")
    set_file = Path(args["set_path"])
    if (
        not set_file.is_absolute()
        or os.path.normpath(str(set_file)) != str(set_file)
        or set_file.suffix.lower() != ".als"
        or not _no_link_path(set_file)
        or set_file.is_symlink()
        or not set_file.is_file()
        or _sha(set_file.read_bytes()) != args["set_sha256"]
    ):
        raise ValueError("saved Set bytes or path do not match the pin")
    files = args["files"]
    if not isinstance(files, dict) or not files or artifact.name not in files:
        raise ValueError("flat package inventory must include the AMXD")
    if any(
        not isinstance(n, str)
        or not n
        or n in {".", ".."}
        or n.startswith(".")
        or "/" in n
        or "\\" in n
        or unicodedata.normalize("NFC", n) != n
        for n in files
    ):
        raise ValueError("inventory names must be flat ordinary filenames")
    folded = [n.casefold() for n in files]
    if len(set(folded)) != len(folded):
        raise ValueError("inventory contains filenames that alias on the target volume")
    for name, digest in files.items():
        _digest(digest, f"inventory {name}")
        path = artifact.parent / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_nlink != 1
            or _sha(path.read_bytes()) != digest
        ):
            raise ValueError(f"package closure mismatch: {name}")
    entries = list(artifact.parent.iterdir())
    actual = {p.name for p in entries}
    if actual != set(files) or any(p.is_symlink() or not p.is_file() for p in entries):
        raise ValueError("package directory does not exactly match flat inventory")
    for name in ("arm_evidence_path", "arm_evidence_sha256"):
        args.setdefault(name, "")
    if bool(args["arm_evidence_path"]) != bool(args["arm_evidence_sha256"]):
        raise ValueError("arm evidence path and digest must be paired")
    if args["arm_evidence_path"]:
        p = Path(args["arm_evidence_path"])
        _digest(args["arm_evidence_sha256"], "arm evidence SHA-256")
        if (
            not p.is_absolute()
            or p.is_symlink()
            or not p.is_file()
            or _sha(p.read_bytes()) != args["arm_evidence_sha256"]
        ):
            raise ValueError("independent arm evidence pin mismatch")
    return args


def prepare(args: dict[str, Any], output: Path) -> dict[str, Any]:
    pins = _pins(dict(args))
    output = output.expanduser()
    if (
        not output.is_absolute()
        or output.exists()
        or not _no_link_path(output.parent)
        or not output.parent.is_dir()
    ):
        raise ValueError(
            "--out must be a new absolute run directory under an existing parent"
        )
    if (
        output.resolve(strict=False).is_relative_to(
            Path(pins["artifact_path"]).parent.resolve()
        )
        or output.resolve(strict=False) == Path(pins["set_path"]).resolve()
    ):
        raise ValueError("run directory must be separate from package and Set paths")
    output.mkdir(mode=0o700)
    if (
        output.is_symlink()
        or stat.S_IMODE(output.stat().st_mode) != 0o700
        or output.stat().st_uid != os.getuid()
    ):
        raise ValueError("run directory must be owned private mode 0700")
    created_wall_ms = time.time_ns() // 1_000_000
    created_mono = time.monotonic_ns()
    sample = _run_adapter("prepare", {"run": str(output), "pins": pins})
    if sample.get("status") != "ready":
        raise ValueError(
            str(sample.get("reason", "adapter did not establish placement readiness"))
        )
    _validate_sample(sample, pins)
    prepared = {
        "format": FORMAT,
        "run": str(output),
        "pins": pins,
        "sample": sample,
        "created_unix_ms": created_wall_ms,
        "created_monotonic_ns": created_mono,
        "run_device": output.stat().st_dev,
        "run_inode": output.stat().st_ino,
    }
    for name in ("finder.png", "live.png"):
        path = output / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"adapter did not create {name}")
        prepared[f"{name.replace('.', '_')}_sha256"] = _sha(path.read_bytes())
    if {p.name for p in output.iterdir()} != {"finder.png", "live.png"}:
        raise ValueError("adapter run folder has unexpected entries")
    _write_once(output / "prepared.json", prepared)
    return {
        "status": "ready",
        "run": str(output),
        "prepared_digest": _sha((output / "prepared.json").read_bytes()),
        "identity": sample.get("identity"),
    }


def dispatch(
    run: Path,
    prepared_digest: str,
    *,
    confirm: bool,
    target_reviewed: bool,
    source_reviewed: bool,
    arm_history_reviewed: bool,
) -> dict[str, Any]:
    run = run.expanduser()
    if (
        not run.is_absolute()
        or os.path.normpath(str(run)) != str(run)
        or not _no_link_path(run)
        or run.is_symlink()
        or stat.S_IMODE(run.stat().st_mode) != 0o700
        or run.stat().st_uid != os.getuid()
    ):
        raise ValueError("run must be an owned private 0700 directory")
    prepared_path = run / "prepared.json"
    prepared, raw = _private_json(prepared_path)
    if (
        prepared.get("format") != FORMAT
        or prepared.get("run") != str(run)
        or prepared.get("run_device") != run.stat().st_dev
        or prepared.get("run_inode") != run.stat().st_ino
    ):
        raise ValueError("prepared receipt format/path mismatch")
    digest = _digest(prepared_digest, "prepared digest")
    if _sha(raw) != digest:
        raise ValueError("prepared digest mismatch")
    pins = _pins(dict(prepared.get("pins", {})))
    if pins != prepared.get("pins"):
        raise ValueError("prepared input pins are not canonical")
    if not confirm or not target_reviewed or not source_reviewed:
        raise ValueError("explicit visual review and confirmation flags are required")
    wall_now, mono_now = time.time_ns() // 1_000_000, time.monotonic_ns()
    created_wall, created_mono = (
        prepared.get("created_unix_ms"),
        prepared.get("created_monotonic_ns"),
    )
    if (
        type(created_wall) is not int
        or type(created_mono) is not int
        or wall_now < created_wall
        or mono_now < created_mono
        or wall_now - created_wall > 90_000
        or mono_now - created_mono > 90_000_000_000
    ):
        raise ValueError("prepared review expired")
    for name in ("finder.png", "live.png"):
        expected = prepared.get(f"{name.replace('.', '_')}_sha256")
        if (
            not (run / name).is_file()
            or (run / name).is_symlink()
            or _sha((run / name).read_bytes()) != expected
        ):
            raise ValueError("reviewed capture changed")
    sample = prepared.get("sample")
    if not isinstance(sample, dict):
        raise TypeError("prepared native sample is missing")
    _validate_sample(sample, pins)
    if (
        sample["identity"].get("arm_off_current") is not True
        and not arm_history_reviewed
    ):
        raise ValueError("separate historical arm-off review is required")
    if {p.name for p in run.iterdir()} != {"prepared.json", "finder.png", "live.png"}:
        raise ValueError("run contains unexpected files or a prior dispatch claim")
    if (run / "intent.json").exists() or (run / "result.json").exists():
        raise ValueError("run is already claimed or has a result")
    intent = {
        "prepared_digest": digest,
        "operator_confirmed": True,
        "target_footer_reviewed": target_reviewed,
        "source_label_icon_reviewed": source_reviewed,
        "arm_history_reviewed": arm_history_reviewed,
    }
    _write_once(run / "intent.json", intent)
    try:
        outcome = _run_adapter(
            "dispatch",
            {"run": str(run), "pins": prepared["pins"], "prepared_digest": digest},
        )
        result = {
            "format": FORMAT,
            "status": outcome["status"],
            "reason": outcome.get("reason"),
            "prepared_digest": digest,
            "postcondition": "not observed; use a separate fresh passive capture",
        }
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        result = {
            "format": FORMAT,
            "status": "unknown",
            "reason": str(error),
            "prepared_digest": digest,
            "postcondition": "not observed; inspect fresh state and do not retry",
        }
    _write_once(run / "result.json", result)
    return result
