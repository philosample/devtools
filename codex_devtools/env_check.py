"""Read-only local environment check: Node, Python 3, pinned Ruff, Ableton Live 12 Beta.

The check reports the resolved path and version of each component. It never
launches Ableton Live or Max: the Live bundle is read through its Info.plist only.
Any path that resolves inside an Ableton Live Suite bundle is refused before it
is executed or read. Every probe is a bounded ``--version`` call.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError

from . import runtime
from .quality import RUFF_VERSION
from .runtime import DEFAULT_LIVE_APP, NODE_VERSION_TIMEOUT_SECONDS, discover_node

LIVE_BETA_BUNDLE_NAME = "Ableton Live 12 Beta.app"
LIVE_BUNDLE_ID = "com.ableton.live"
LIVE_INFO_SUFFIX = Path("Contents/Info.plist")
LIVE_EXECUTABLE_SUFFIX = Path("Contents/MacOS/Live")
MAX_INFO_PLIST_BYTES = 1024 * 1024
PROBE_TIMEOUT_SECONDS = NODE_VERSION_TIMEOUT_SECONDS
# ruff.toml targets py310; the tests also use parenthesized context managers.
MIN_PYTHON = (3, 10)
COMPONENTS = ("node", "python", "ruff", "ableton_live_12_beta")

# Any path component that names a Live edition with "Suite" (for example
# "Ableton Live 12 Suite.app"). The Beta bundle name never matches.
_SUITE_PART = re.compile(r"\bLive\b[^/]*\bSuite\b", re.IGNORECASE)
_PYTHON_VERSION = re.compile(r"Python (\d+)\.(\d+)\.(\d+)")


def _inside_suite(path: Path) -> bool:
    return any(_SUITE_PART.search(part) for part in path.parts)


def _ok(path: str, version: str, provenance: str, **extra: Any) -> dict[str, Any]:
    return {
        "available": True,
        "path": path,
        "version": version,
        "provenance": provenance,
        "error": None,
        **extra,
    }


def _missing(
    error: str, *, path: str | None = None, provenance: str | None = None, **extra: Any
) -> dict[str, Any]:
    return {
        "available": False,
        "path": path,
        "version": None,
        "provenance": provenance,
        "error": error,
        **extra,
    }


def _suite_refusal(path: Path, provenance: str) -> dict[str, Any]:
    return _missing(
        f"refused: {path} resolves inside an Ableton Live Suite bundle",
        path=str(path),
        provenance=provenance,
    )


def _probe_version(path: Path) -> tuple[str | None, str | None]:
    """Run ``path --version`` with a fixed timeout; return (first line, error)."""
    try:
        result = subprocess.run(
            [str(path), "--version"],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"--version timed out after {PROBE_TIMEOUT_SECONDS} seconds"
    except OSError as exc:
        return None, f"could not execute: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        suffix = f": {detail[:240]}" if detail else ""
        return None, f"--version exited with status {result.returncode}{suffix}"
    lines = (result.stdout or result.stderr).strip().splitlines()
    if not lines:
        return None, "--version returned no output"
    return lines[0].strip(), None


def _check_node(live_app: Path | None, search_path: str | None) -> dict[str, Any]:
    # Refuse Suite paths before discover_node executes anything. A usable PATH
    # node is still reported when the requested Live bundle is a Suite bundle:
    # that bundle is refused by the Live check, and Node never falls back to it.
    found_on_path = shutil.which("node", path=search_path)
    if found_on_path is not None:
        resolved = Path(found_on_path).resolve(strict=False)
        if _inside_suite(resolved):
            return _suite_refusal(resolved, "PATH")
    app_for_node = live_app
    if live_app is not None and _inside_suite(
        Path(live_app).expanduser().resolve(strict=False)
    ):
        app_for_node = None
    bundled_source = (
        Path(app_for_node).expanduser()
        if app_for_node is not None
        else DEFAULT_LIVE_APP
    )
    bundled = runtime._candidate_from_app(bundled_source).resolve(strict=False)
    if _inside_suite(bundled):
        return _suite_refusal(bundled, "bundled Max Node")

    found = discover_node(app_for_node, search_path=search_path)
    attempts = found["attempts"]
    if not found["available"]:
        return _missing(found["error"], attempts=attempts)
    selected = Path(found["path"])
    if _inside_suite(selected):
        return _suite_refusal(selected, found["provenance"])
    return _ok(
        found["path"],
        found["version"],
        found["provenance"],
        attempts=attempts,
    )


def _check_python(search_path: str | None) -> dict[str, Any]:
    found = shutil.which("python3", path=search_path)
    if found is None:
        return _missing("python3 was not found on PATH", provenance="PATH")
    resolved = Path(found).resolve(strict=False)
    if _inside_suite(resolved):
        return _suite_refusal(resolved, "PATH")
    text, error = _probe_version(resolved)
    if error is not None:
        return _missing(error, path=str(resolved), provenance="PATH")
    match = _PYTHON_VERSION.fullmatch(text or "")
    if match is None:
        return _missing(
            f"unrecognized Python version output: {(text or '')[:120]!r}",
            path=str(resolved),
            provenance="PATH",
        )
    version = ".".join(match.groups())
    if (int(match.group(1)), int(match.group(2))) < MIN_PYTHON:
        minimum = ".".join(str(part) for part in MIN_PYTHON)
        return _missing(
            f"Python {minimum} or newer is required, found {version}",
            path=str(resolved),
            provenance="PATH",
        )
    return _ok(str(resolved), version, "PATH")


def _check_ruff(search_path: str | None) -> dict[str, Any]:
    name = f"ruff-{RUFF_VERSION}"
    found = shutil.which(name, path=search_path)
    if found is None:
        return _missing(
            f"{name} was not found on PATH; run "
            "python3 -m codex_devtools.quality bootstrap",
            provenance="PATH",
        )
    resolved = Path(found).resolve(strict=False)
    if _inside_suite(resolved):
        return _suite_refusal(resolved, "PATH")
    text, error = _probe_version(resolved)
    if error is not None:
        return _missing(error, path=str(resolved), provenance="PATH")
    expected = f"ruff {RUFF_VERSION}"
    if text != expected:
        return _missing(
            f"expected {expected}, found {(text or '')[:120]!r}",
            path=str(resolved),
            provenance="PATH",
        )
    return _ok(str(resolved), RUFF_VERSION, "PATH")


def _read_info_plist(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError("Info.plist is missing")
    if path.stat().st_size > MAX_INFO_PLIST_BYTES:
        raise ValueError("Info.plist is larger than 1 MiB")
    with path.open("rb") as stream:
        value = plistlib.load(stream)
    if not isinstance(value, dict):
        raise TypeError("Info.plist is not a dictionary")
    return value


def _check_live_beta(live_app: Path | None) -> dict[str, Any]:
    provenance = (
        "explicit path" if live_app is not None else "default Ableton Live 12 Beta path"
    )
    requested = (
        Path(live_app).expanduser() if live_app is not None else DEFAULT_LIVE_APP
    )
    app = requested.resolve(strict=False)
    if _inside_suite(app):
        return _suite_refusal(app, provenance)
    if app.name != LIVE_BETA_BUNDLE_NAME:
        return _missing(
            f"expected a bundle named {LIVE_BETA_BUNDLE_NAME}, found {app.name!r}",
            path=str(app),
            provenance=provenance,
        )
    if not app.is_dir():
        return _missing("bundle does not exist", path=str(app), provenance=provenance)
    info_path = (app / LIVE_INFO_SUFFIX).resolve(strict=False)
    if _inside_suite(info_path):
        return _suite_refusal(info_path, provenance)
    try:
        info = _read_info_plist(info_path)
    except (
        OSError,
        ValueError,
        TypeError,
        plistlib.InvalidFileException,
        ExpatError,
    ) as exc:
        return _missing(
            f"could not read Info.plist: {exc}", path=str(app), provenance=provenance
        )
    identifier = info.get("CFBundleIdentifier")
    if identifier != LIVE_BUNDLE_ID:
        return _missing(
            f"bundle identifier is {identifier!r}, expected {LIVE_BUNDLE_ID!r}",
            path=str(app),
            provenance=provenance,
        )
    short = info.get("CFBundleShortVersionString")
    if not isinstance(short, str) or not short.startswith("12"):
        return _missing(
            f"version {short!r} is not Ableton Live 12",
            path=str(app),
            provenance=provenance,
        )
    executable = (app / LIVE_EXECUTABLE_SUFFIX).resolve(strict=False)
    if _inside_suite(executable):
        return _suite_refusal(executable, provenance)
    if not executable.is_file() or not os.access(executable, os.X_OK):
        return _missing(
            f"Live executable is missing or not executable: {executable}",
            path=str(app),
            provenance=provenance,
        )
    build = info.get("CFBundleVersion")
    return _ok(
        str(app),
        short,
        provenance,
        build=str(build) if build is not None else None,
        executable=str(executable),
    )


def check_environment(
    *, live_app: Path | None = None, search_path: str | None = None
) -> dict[str, Any]:
    """Return availability, path, and version for each component.

    ``live_app`` replaces the default Ableton Live 12 Beta bundle; ``search_path``
    replaces PATH for the node, python3, and pinned Ruff lookups. Nothing is
    launched, installed, or written.
    """
    components = {
        "node": _check_node(live_app, search_path),
        "python": _check_python(search_path),
        "ruff": _check_ruff(search_path),
        "ableton_live_12_beta": _check_live_beta(live_app),
    }
    missing = sorted(name for name in COMPONENTS if not components[name]["available"])
    result: dict[str, Any] = {
        "available": not missing,
        "components": components,
        "missing": missing,
    }
    if missing:
        result["error"] = "Missing or unusable: " + "; ".join(
            f"{name} ({components[name]['error']})" for name in missing
        )
    return result


def describe_lines(result: dict[str, Any]) -> list[str]:
    """Human-readable component lines in a stable order."""
    lines = []
    for name in COMPONENTS:
        component = result["components"][name]
        if component["available"]:
            detail = f"{component['path']} {component['version']}"
            if component.get("build"):
                detail += f" build {component['build']}"
            lines.append(f"{name}: {detail}")
        else:
            lines.append(f"{name}: unavailable: {component['error']}")
    return lines
