"""Inspect or open Live Settings on the Tempo & MIDI tab through bounded AX."""

from __future__ import annotations

import json
import platform
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

FORMAT = "codex-devtools-live-settings-tab-v1"
BETA_FORMAT = "codex-devtools-live-settings-tab-v2"
LIVE_BUNDLE_ID = "com.ableton.live"
LIVE_BETA_APP_PATH = "/Applications/Ableton Live 12 Beta.app"
LIVE_BETA_EXECUTABLE_PATH = f"{LIVE_BETA_APP_PATH}/Contents/MacOS/Live"
MAX_WINDOW_TITLE_BYTES = 256
NATIVE_TIMEOUT_SECONDS = 30
_GENERATION = re.compile(r"^[1-9][0-9]{5,24}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ACTION_VALUES = {
    "activate": {"not_attempted", "outcome_unknown", "frontmost_verified"},
    "raise_source_window": {"not_attempted", "outcome_unknown", "AXRaise_succeeded"},
    "settings_menu": {"not_attempted", "outcome_unknown", "AXPress_succeeded"},
    "tempo_midi_tab": {"not_attempted", "outcome_unknown", "AXPress_succeeded"},
}


def _validate_inputs(
    pid: int,
    expected_bundle_id: str,
    window_title: str,
    expected_generation: str | None,
    execute: bool,
    beta_target: bool,
    expected_app_bundle_path: str | None,
    expected_executable_path: str | None,
    expected_document_url: str | None,
    expected_set_sha256: str | None,
) -> None:
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    if expected_bundle_id != LIVE_BUNDLE_ID:
        raise ValueError("expected bundle identifier must be com.ableton.live")
    if (
        not isinstance(window_title, str)
        or not window_title
        or len(window_title.encode("utf-8")) > MAX_WINDOW_TITLE_BYTES
        or any(ord(character) < 32 for character in window_title)
    ):
        raise ValueError(
            "exact Live window title must contain 1 to 256 printable UTF-8 bytes"
        )
    if expected_generation is not None and (
        not isinstance(expected_generation, str)
        or _GENERATION.fullmatch(expected_generation) is None
    ):
        raise ValueError(
            "expected process generation must be the integer token from inspection"
        )
    if execute and expected_generation is None:
        raise ValueError(
            "--execute requires --expected-generation from a prior inspection"
        )
    beta_values = (
        expected_app_bundle_path,
        expected_executable_path,
        expected_document_url,
        expected_set_sha256,
    )
    if beta_target:
        if expected_generation is None or any(value is None for value in beta_values):
            raise ValueError(
                "--beta-target requires generation, app bundle, executable, document URL, and Set SHA-256 pins"
            )
        bundle_path = expected_app_bundle_path
        executable_path = expected_executable_path
        if (
            not isinstance(bundle_path, str)
            or bundle_path != LIVE_BETA_APP_PATH
            or not Path(bundle_path).is_absolute()
            or Path(bundle_path).as_posix() != bundle_path
            or "beta" not in Path(bundle_path).name.lower()
            or Path(bundle_path).suffix != ".app"
            or ".." in Path(bundle_path).parts
        ):
            raise ValueError(
                "Beta app bundle path must be an absolute canonical .app path"
            )
        if not isinstance(executable_path, str):
            raise ValueError("Beta executable path must be a string")
        executable = Path(executable_path)
        if (
            not executable.is_absolute()
            or executable_path != LIVE_BETA_EXECUTABLE_PATH
            or executable.as_posix() != executable_path
            or ".." in executable.parts
            or executable.name != "Live"
            or executable.parent.parent.parent != Path(bundle_path)
            or executable.parent.name != "MacOS"
        ):
            raise ValueError(
                "Beta executable path must be the canonical Live binary inside the pinned app bundle"
            )
        if (
            not isinstance(expected_document_url, str)
            or len(expected_document_url.encode("utf-8")) > 4096
        ):
            raise ValueError("expected document URL must be a bounded string")
        document = urlsplit(expected_document_url)
        try:
            document_path = unquote(document.path, errors="strict")
            canonical_document_url = Path(document_path).as_uri()
        except (UnicodeError, ValueError):
            canonical_document_url = ""
        if (
            document.scheme != "file"
            or document.netloc
            or not document.path.startswith("/")
            or document.query
            or document.fragment
            or canonical_document_url != expected_document_url
        ):
            raise ValueError(
                "expected document URL must be a canonical absolute local file URL"
            )
        if (
            not isinstance(expected_set_sha256, str)
            or _SHA256.fullmatch(expected_set_sha256) is None
        ):
            raise ValueError(
                "expected Set SHA-256 must be 64 lowercase hexadecimal characters"
            )
    elif any(value is not None for value in beta_values):
        raise ValueError("Beta identity pins require the explicit --beta-target mode")


def _unknown_receipt(
    *,
    pid: int,
    bundle_id: str,
    window_title: str,
    generation: str | None,
    execute: bool,
    phase: str,
    error: str,
    beta_identity: dict | None = None,
) -> dict:
    actions = {
        name: ("outcome_unknown" if execute else "not_attempted")
        for name in _ACTION_VALUES
    }
    receipt = {
        "format": BETA_FORMAT if beta_identity is not None else FORMAT,
        "status": "stopped",
        "phase": phase,
        "read_only": not execute,
        "target": {
            "pid": pid,
            "bundle_identifier": bundle_id,
            "process_generation": None,
        },
        "expected_generation": generation,
        "source_window": {
            "title": window_title,
            "on_current_desktop": False,
            "window_number": None,
        },
        "settings": {
            "window_title": "Settings",
            "window_observed": False,
            "tab_identifier": "midiTabButton",
            "tab_control_observed": False,
            "tab_selected_state_read": False,
            "tab_selected": None,
        },
        "actions": actions,
        "midi_preference_values_read": False,
        "midi_preference_values_changed": False,
        "manual_inspection_required": execute,
        "error": error,
        "evidence_limit": _selection_evidence_limit(False, None),
    }
    if beta_identity is not None:
        receipt["target_identity"] = {**beta_identity, "verified": False}
    return receipt


def _selection_evidence_limit(state_read: bool, selected: bool | None) -> str:
    if not state_read:
        selection = "Tempo & MIDI radio-button selection state was not read"
    elif selected:
        selection = "Tempo & MIDI radio-button AXValue was read back selected"
    else:
        selection = "Tempo & MIDI radio-button AXValue was read back not selected"
    return f"{selection}; MIDI preference checkbox values were neither read nor changed"


def _valid_report(
    value: object,
    *,
    pid: int,
    bundle_id: str,
    window_title: str,
    generation: str | None,
    execute: bool,
    returncode: int,
    beta_identity: dict | None,
) -> bool:
    expected_format = BETA_FORMAT if beta_identity is not None else FORMAT
    if not isinstance(value, dict) or value.get("format") != expected_format:
        return False
    expected_top_level = {
        "format",
        "status",
        "phase",
        "read_only",
        "target",
        "expected_generation",
        "source_window",
        "settings",
        "actions",
        "midi_preference_values_read",
        "midi_preference_values_changed",
        "manual_inspection_required",
        "error",
        "evidence_limit",
    }
    if beta_identity is not None:
        expected_top_level.add("target_identity")
    if set(value) != expected_top_level:
        return False
    target = value.get("target")
    if (
        not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != bundle_id
    ):
        return False
    target_generation = target.get("process_generation")
    if target_generation is not None and (
        not isinstance(target_generation, str)
        or _GENERATION.fullmatch(target_generation) is None
    ):
        return False
    if value.get("status") != "stopped" and (
        target_generation is None
        or (generation is not None and target_generation != generation)
    ):
        return False
    if value.get("expected_generation") != generation:
        return False
    if beta_identity is not None:
        identity = value.get("target_identity")
        if (
            not isinstance(identity, dict)
            or set(identity) != {*beta_identity, "verified"}
            or any(
                identity.get(key) != expected for key, expected in beta_identity.items()
            )
            or type(identity.get("verified")) is not bool
            or (
                value.get("status") in {"ready", "selected"}
                and identity["verified"] is not True
            )
        ):
            return False
    window = value.get("source_window")
    if (
        not isinstance(window, dict)
        or window.get("title") != window_title
        or type(window.get("on_current_desktop")) is not bool
        or (
            window.get("window_number") is not None
            and type(window.get("window_number")) is not int
        )
    ):
        return False
    settings = value.get("settings")
    if (
        not isinstance(settings, dict)
        or settings.get("window_title") != "Settings"
        or type(settings.get("window_observed")) is not bool
        or settings.get("tab_identifier") != "midiTabButton"
        or type(settings.get("tab_control_observed")) is not bool
        or type(settings.get("tab_selected_state_read")) is not bool
        or (
            settings.get("tab_selected") is not None
            and type(settings.get("tab_selected")) is not bool
        )
        or (
            settings["tab_selected_state_read"]
            is not (settings["tab_selected"] is not None)
        )
    ):
        return False
    actions = value.get("actions")
    if not isinstance(actions, dict) or set(actions) != set(_ACTION_VALUES):
        return False
    if any(
        actions.get(name) not in allowed for name, allowed in _ACTION_VALUES.items()
    ):
        return False
    if (
        value.get("read_only") is not (not execute)
        or value.get("midi_preference_values_read") is not False
        or value.get("midi_preference_values_changed") is not False
        or value.get("manual_inspection_required")
        is not any(action != "not_attempted" for action in actions.values())
        or not isinstance(value.get("phase"), str)
        or not value["phase"]
        or value.get("evidence_limit")
        != _selection_evidence_limit(
            settings["tab_selected_state_read"], settings["tab_selected"]
        )
    ):
        return False
    if value.get("error") is not None and not isinstance(value.get("error"), str):
        return False
    if value["status"] == "ready":
        return (
            not execute
            and returncode == 0
            and window["on_current_desktop"] is True
            and actions == dict.fromkeys(_ACTION_VALUES, "not_attempted")
        )
    if value["status"] == "selected":
        return (
            execute
            and returncode == 0
            and window["on_current_desktop"] is True
            and settings["window_observed"] is True
            and settings["tab_control_observed"] is True
            and settings["tab_selected_state_read"] is True
            and settings["tab_selected"] is True
            and actions["activate"] == "frontmost_verified"
            and actions["settings_menu"] == "AXPress_succeeded"
            and actions["tempo_midi_tab"] == "AXPress_succeeded"
            and value["manual_inspection_required"] is True
        )
    if value["status"] == "stopped":
        return (
            returncode != 0
            and isinstance(value.get("error"), str)
            and bool(value["error"])
        )
    return False


def run_live_settings_tab(
    pid: int,
    *,
    expected_bundle_id: str,
    window_title: str,
    expected_generation: str | None = None,
    execute: bool = False,
    beta_target: bool = False,
    expected_app_bundle_path: str | None = None,
    expected_executable_path: str | None = None,
    expected_document_url: str | None = None,
    expected_set_sha256: str | None = None,
) -> dict:
    """Inspect or open Settings on Tempo & MIDI for one exact Live process/window."""
    _validate_inputs(
        pid,
        expected_bundle_id,
        window_title,
        expected_generation,
        execute,
        beta_target,
        expected_app_bundle_path,
        expected_executable_path,
        expected_document_url,
        expected_set_sha256,
    )
    if platform.system() != "Darwin":
        raise ValueError("Live Settings AX control requires macOS")

    helper = Path(__file__).with_name("live_settings_tab.swift")
    command = [
        "/usr/bin/swift",
        str(helper),
        "--pid",
        str(pid),
        "--bundle-id",
        expected_bundle_id,
        "--window-title",
        window_title,
    ]
    if expected_generation is not None:
        command.extend(("--expected-generation", expected_generation))
    beta_identity = None
    if beta_target:
        beta_identity = {
            "mode": "beta_exact",
            "app_bundle_path": expected_app_bundle_path,
            "executable_path": expected_executable_path,
            "document_url": expected_document_url,
            "set_sha256": expected_set_sha256,
        }
        command.extend(
            (
                "--beta-target",
                "--expected-app-bundle-path",
                expected_app_bundle_path,
                "--expected-executable-path",
                expected_executable_path,
                "--expected-document-url",
                expected_document_url,
                "--expected-set-sha256",
                expected_set_sha256,
            )
        )
    if execute:
        command.append("--execute")

    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=NATIVE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return _unknown_receipt(
            pid=pid,
            bundle_id=expected_bundle_id,
            window_title=window_title,
            generation=expected_generation,
            execute=execute,
            phase="native-helper-timeout",
            error="native AX helper timed out; inspect Live before any retry",
            beta_identity=beta_identity,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return _unknown_receipt(
            pid=pid,
            bundle_id=expected_bundle_id,
            window_title=window_title,
            generation=expected_generation,
            execute=False,
            phase="native-helper-launch",
            error=f"native AX helper could not launch: {error}",
            beta_identity=beta_identity,
        )

    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        if execute:
            return _unknown_receipt(
                pid=pid,
                bundle_id=expected_bundle_id,
                window_title=window_title,
                generation=expected_generation,
                execute=True,
                phase="native-helper-invalid-output",
                error=result.stderr.strip()[-2000:]
                or "native AX helper returned invalid JSON; inspect Live before any retry",
                beta_identity=beta_identity,
            )
        raise ValueError(
            result.stderr.strip()[-2000:] or "native AX helper returned invalid JSON"
        )

    if not _valid_report(
        report,
        pid=pid,
        bundle_id=expected_bundle_id,
        window_title=window_title,
        generation=expected_generation,
        execute=execute,
        returncode=result.returncode,
        beta_identity=beta_identity,
    ):
        if execute:
            return _unknown_receipt(
                pid=pid,
                bundle_id=expected_bundle_id,
                window_title=window_title,
                generation=expected_generation,
                execute=True,
                phase="native-helper-invalid-receipt",
                error="native AX helper receipt failed target/action validation; inspect Live before any retry",
                beta_identity=beta_identity,
            )
        raise ValueError("native AX helper returned an invalid read-only receipt")
    return report
