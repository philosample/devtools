"""Command line entry point for codex-devtools."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from .deploy import apply_plan, make_plan, rollback, verify_plan
from .max_ref import SECTIONS as MAX_REF_SECTIONS
from .maxfiles import decode_file, extract_archive, graph_report, inventory, sha256
from .test_runner import DEFAULT_LINES, DEFAULT_TIMEOUT_SECONDS, run_tests
from .wait import (
    DEFAULT_POLL_SECONDS,
    parse_deadline,
    parse_pid,
    parse_poll,
    parse_port,
    parse_start_time,
)

EXCLUDED_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "outputs",
    "work",
}
EXCLUDED_FILES = {".git", ".DS_Store"}


def _json_out(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _json_line(value) -> None:
    print(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        flush=True,
    )


def _manifest(root: Path, destination: Path) -> dict:
    if not root.is_dir():
        raise ValueError(f"manifest root is not a directory: {root}")
    root.resolve()
    output_abs = destination.resolve()
    files = []
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in EXCLUDED_DIRS and not (Path(current) / d).is_symlink()
        )
        for name in sorted(names):
            if name in EXCLUDED_FILES:
                continue
            path = Path(current) / name
            if path.is_symlink() or not path.is_file():
                continue
            if path.resolve() == output_abs:
                continue
            relative = path.relative_to(root).as_posix()
            files.append(
                {
                    "path": relative,
                    "bytes": path.stat().st_size,
                    "sha256": sha256(path.read_bytes()),
                }
            )
    files.sort(key=lambda item: item["path"])
    return {"format": "codex-devtools-hash-manifest-v1", "root": ".", "files": files}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m codex_devtools",
        description="Max archive, source-tree, and explicit artifact deployment utilities",
    )
    commands = parser.add_subparsers(dest="group", required=True)
    max_cmd = commands.add_parser("max", help="inspect, extract, or validate Max files")
    max_sub = max_cmd.add_subparsers(dest="action", required=True)
    inspect = max_sub.add_parser(
        "inspect", help="inventory an MXF, AMXD, or Max JSON file"
    )
    inspect.add_argument("path", type=Path)
    inspect.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    extract = max_sub.add_parser(
        "extract", help="extract embedded archive entries byte-for-byte"
    )
    extract.add_argument("path", type=Path)
    extract.add_argument("--out", required=True, type=Path)
    validate = max_sub.add_parser(
        "validate", help="check JSON syntax and patch graph ports"
    )
    validate.add_argument("path", type=Path)
    validate.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    validate.add_argument(
        "--native-inline-inputs",
        action="store_true",
        help="preflight pcontrol cords to actual dedicated inlets in inline p subpatches",
    )
    amxd_check = max_sub.add_parser(
        "amxd-check",
        help="read-only static checks of built AMXD files (ports, shared names, parameters, gate defaults, gen~ codeboxes)",
    )
    amxd_check.add_argument("paths", nargs="+", type=Path, help="AMXD file(s) to check")
    amxd_check.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    query = max_sub.add_parser(
        "query",
        help="read-only object, cord, parameter, and two-device queries over a Max file",
    )
    query.add_argument("path", type=Path)
    query.add_argument(
        "--class",
        dest="class_name",
        metavar="NAME",
        help="exact object class (newobj first token, or maxclass)",
    )
    query.add_argument(
        "--name",
        metavar="REGEX",
        help="regex on scripting name or Live parameter long/short name",
    )
    query.add_argument("--text", metavar="REGEX", help="regex on object text")
    query.add_argument(
        "--path",
        dest="patcher_path",
        metavar="PATCHER",
        help="patcher path such as root or 'root/p sub' (applies to --cords, object listings, --params)",
    )
    query_modes = query.add_mutually_exclusive_group()
    query_modes.add_argument(
        "--cords",
        metavar="ID_OR_NAME",
        help="cords into and out of one object (id or scripting name)",
    )
    query_modes.add_argument(
        "--params",
        action="store_true",
        help="Live parameters in Parameter Order (honors --name)",
    )
    query_modes.add_argument(
        "--diff",
        metavar="OTHER",
        type=Path,
        help="objects, cords, and parameters that differ from another device",
    )
    query.add_argument(
        "--layout",
        action="store_true",
        help="with --diff, report position-only changes too",
    )
    query.add_argument(
        "--limit", type=int, default=100, help="maximum result lines (default 100)"
    )
    query.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    package = max_sub.add_parser(
        "package-m4l-candidate",
        help="build an unfrozen M4L MIDI-effect candidate with declared sidecars",
    )
    package.add_argument(
        "--source-root",
        required=True,
        type=Path,
        help="root constraining the source maxpat and dependency files",
    )
    package.add_argument(
        "--source",
        required=True,
        type=Path,
        help="M4L MIDI-effect source .maxpat (relative to source root or inside it)",
    )
    package.add_argument(
        "--template",
        required=True,
        type=Path,
        help="unfrozen raw-patcher MIDI-effect .amxd template",
    )
    package.add_argument(
        "--dependency-allowlist",
        required=True,
        type=Path,
        help="JSON array of {name, source} dependency entries",
    )
    package.add_argument(
        "--out", required=True, type=Path, help="new output directory; must not exist"
    )
    preview = max_sub.add_parser(
        "preview",
        help="inspect source geometry and optionally export a static SVG schematic",
    )
    preview.add_argument(
        "path", type=Path, help="Max patcher source (no Max/JSUI code is executed)"
    )
    preview.add_argument(
        "--out", type=Path, help="new SVG output path; refuses overwrite"
    )
    ref = max_sub.add_parser(
        "ref",
        help="show inlets, outlets, messages, and attributes from installed Max reference pages",
    )
    ref.add_argument(
        "object", help="object name, e.g. the page name without .maxref.xml"
    )
    ref.add_argument(
        "--refpages",
        type=Path,
        help="refpages folder holding max-ref and m4l-ref (default: search /Applications)",
    )
    ref.add_argument(
        "--section",
        choices=MAX_REF_SECTIONS,
        help="print one section in full, with digests and clipped descriptions",
    )
    hash_cmd = commands.add_parser("hash", help="hash a source tree")
    hash_sub = hash_cmd.add_subparsers(dest="action", required=True)
    manifest = hash_sub.add_parser(
        "manifest", help="write a deterministic source-file hash manifest"
    )
    manifest.add_argument("path", type=Path)
    manifest.add_argument("--out", required=True, type=Path)
    deploy = commands.add_parser(
        "deploy", help="plan, apply, verify, or roll back listed artifact deployment"
    )
    deploy_sub = deploy.add_subparsers(dest="action", required=True)
    plan = deploy_sub.add_parser(
        "plan",
        help="hash listed sources and current destinations without writing to destinations",
    )
    plan.add_argument("manifest", type=Path)
    plan.add_argument("--source-root", required=True, type=Path)
    plan.add_argument("--destination-root", required=True, type=Path)
    plan.add_argument("--out", required=True, type=Path)
    apply = deploy_sub.add_parser(
        "apply", help="apply an unchanged plan and preserve overwritten files"
    )
    apply.add_argument("plan", type=Path)
    apply.add_argument("--backup-root", required=True, type=Path)
    verify = deploy_sub.add_parser(
        "verify",
        help="check planned source and deployed destination hashes without writing",
    )
    verify.add_argument("plan", type=Path)
    undo = deploy_sub.add_parser("rollback", help="restore files from an apply receipt")
    undo.add_argument("receipt", type=Path)
    midi = commands.add_parser(
        "midi",
        help="capture MIDI input or inspect/run isolated transport checks",
    )
    midi_sub = midi.add_subparsers(dest="action", required=True)
    midi_sub.add_parser(
        "endpoints", help="read-only CoreMIDI inventory (macOS + Swift)"
    )
    template = midi_sub.add_parser(
        "template", help="create a local single-source capture template"
    )
    template.add_argument(
        "--source", required=True, help="exact source name or displayName"
    )
    template.add_argument("--out", required=True, type=Path)
    report = midi_sub.add_parser(
        "report", help="summarize a saved capture and optionally assert event counts"
    )
    report.add_argument("path", type=Path)
    report.add_argument("--expect", type=Path)
    report.add_argument(
        "--receipt",
        type=Path,
        help="verify the matching capture receipt and exact source identity",
    )
    export = midi_sub.add_parser(
        "export", help="decode a saved capture without opening any app"
    )
    export.add_argument("path", type=Path)
    export.add_argument("--out", required=True, type=Path)
    export.add_argument("--format", choices=["json", "csv"], default="json")
    capture = midi_sub.add_parser(
        "capture", help="explicit macOS GUI capture in an isolated document"
    )
    capture.add_argument("--template", required=True, type=Path)
    capture.add_argument(
        "--out",
        required=True,
        type=Path,
        help="new run directory; refuses existing paths",
    )
    capture.add_argument("--seconds", required=True, type=float)
    capture.add_argument("--max-events", type=int, default=100000)
    loopback = midi_sub.add_parser(
        "loopback",
        help="send an isolated CoreMIDI fixture to a private virtual destination",
    )
    loopback.add_argument(
        "--out",
        required=True,
        type=Path,
        help="new local JSON evidence file; refuses overwrite",
    )
    loopback.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="callback wait bound in seconds (0.05–30)",
    )
    source_capture = midi_sub.add_parser(
        "source-capture",
        help="passively capture raw MIDI packets from one pinned CoreMIDI source",
    )
    source_capture.add_argument("--source-uid", required=True, type=int)
    source_capture.add_argument("--out", required=True, type=Path)
    source_capture.add_argument("--seconds", type=float, default=5.0)
    source_capture.add_argument("--max-events", type=int, default=256)
    source_capture.add_argument("--max-bytes", type=int, default=4096)
    row5 = midi_sub.add_parser(
        "row5-capture-play",
        help="run one guarded 16-second Play from a validated passive-source READY",
    )
    row5.add_argument("--pid", required=True, type=int)
    row5.add_argument("--expected-bundle-id", required=True)
    row5.add_argument("--set", required=True, type=Path)
    row5.add_argument("--expected-output-count", required=True, type=int)
    row5.add_argument("--source-uid", required=True, type=int)
    row5.add_argument("--expected-source-name")
    row5.add_argument("--expected-input-count", type=int)
    row5.add_argument("--input-route-name")
    row5.add_argument("--expected-track-name")
    row5.add_argument("--expected-output-type")
    row5.add_argument("--expected-output-channel")
    row5.add_argument("--capture-out", required=True, type=Path)
    row5.add_argument("--transport-receipt", required=True, type=Path)
    row5.add_argument("--max-events", type=int, default=256)
    row5.add_argument("--max-bytes", type=int, default=4096)
    capture_play = midi_sub.add_parser(
        "capture-play",
        help="capture one passive MIDI source and run one guarded fixed-profile Play",
    )
    capture_play.add_argument(
        "--profile", required=True, choices=("one-case", "one-case-preflight")
    )
    capture_play.add_argument("--pid", required=True, type=int)
    capture_play.add_argument("--expected-bundle-id", required=True)
    capture_play.add_argument("--set", required=True, type=Path)
    capture_play.add_argument("--expected-output-count", required=True, type=int)
    capture_play.add_argument("--source-uid", required=True, type=int)
    capture_play.add_argument("--expected-source-name")
    capture_play.add_argument("--expected-input-count", type=int)
    capture_play.add_argument("--input-route-name")
    capture_play.add_argument("--expected-track-name")
    capture_play.add_argument("--expected-output-type")
    capture_play.add_argument("--expected-output-channel")
    capture_play.add_argument("--capture-out", required=True, type=Path)
    capture_play.add_argument("--transport-receipt", required=True, type=Path)
    capture_play.add_argument("--max-events", type=int, default=256)
    capture_play.add_argument("--max-bytes", type=int, default=4096)
    ax = commands.add_parser(
        "ax", help="inspect macOS Accessibility and perform explicit bounded controls"
    )
    ax_sub = ax.add_subparsers(dest="action", required=True)
    ax_snapshot = ax_sub.add_parser(
        "snapshot",
        help="snapshot one exact PID without UI actions or permission prompts",
    )
    ax_snapshot.add_argument("--pid", type=int, required=True)
    ax_snapshot.add_argument(
        "--window-title", help="descend into exactly one window with this exact title"
    )
    ax_snapshot.add_argument("--max-elements", type=int, default=500)
    ax_snapshot.add_argument("--max-depth", type=int, default=10)
    placement = ax_sub.add_parser(
        "live-amxd-placement",
        help="prepare or dispatch one explicitly approved guarded AMXD drag",
    )
    placement_sub = placement.add_subparsers(dest="placement_action", required=True)
    place_prepare = placement_sub.add_parser(
        "prepare", help="capture a passive exact source/target pair"
    )
    for flag in (
        "live-pid",
        "live-generation-us",
        "set",
        "set-sha256",
        "artifact",
        "artifact-sha256",
        "inventory",
        "inventory-sha256",
        "finder-pid",
        "finder-window-id",
        "track-ordinal",
        "track-title",
        "track-count",
        "out",
    ):
        place_prepare.add_argument(
            "--" + flag,
            required=True,
            type=Path
            if flag in {"set", "artifact", "inventory", "out"}
            else int
            if flag
            in {
                "live-pid",
                "live-generation-us",
                "finder-pid",
                "finder-window-id",
                "track-ordinal",
                "track-count",
            }
            else str,
        )
    place_prepare.add_argument("--arm-evidence", type=Path)
    place_prepare.add_argument("--arm-evidence-sha256")
    place_dispatch = placement_sub.add_parser(
        "dispatch", help="approve and post one fixed drag from a prepared run"
    )
    place_dispatch.add_argument("--run", type=Path, required=True)
    place_dispatch.add_argument("--prepared-digest", required=True)
    place_dispatch.add_argument("--confirm", action="store_true", required=True)
    place_dispatch.add_argument(
        "--review-target-footer", action="store_true", required=True
    )
    place_dispatch.add_argument(
        "--review-source-label-icon", action="store_true", required=True
    )
    place_dispatch.add_argument("--review-arm-history", action="store_true")
    doc_capture = ax_sub.add_parser(
        "live-document-capture",
        help="capture a read-only identity bundle for one saved Live Set",
    )
    doc_capture.add_argument("--pid", required=True, type=int)
    doc_capture.add_argument("--set", required=True, type=Path)
    doc_capture.add_argument("--out", required=True, type=Path)
    doc_capture.add_argument(
        "--editor-title",
        help="also observe one exact visible editor window without activating or acting",
    )
    doc_capture.add_argument(
        "--editor-png",
        action="store_true",
        help="include a read-only PNG of that exact editor between AX observations",
    )
    doc_capture.add_argument("--expected-generation", type=int)
    doc_capture.add_argument("--expected-set-sha256")
    doc_capture.add_argument("--expected-live-version")
    doc_capture.add_argument("--expected-live-build")
    doc_capture.add_argument(
        "--observe-track-selection",
        action="store_true",
        help="include read-only AXSelected observations for regular Track title rows",
    )
    doc_capture.add_argument("--expected-track-ordinal-one-based", type=int)
    doc_capture.add_argument("--expected-track-title")
    mapper = ax_sub.add_parser(
        "live-mapper",
        help="resolve the named first-device mapper checkbox; --execute presses it once",
    )
    mapper.add_argument("--pid", type=int, required=True)
    mapper.add_argument("--set", type=Path, required=True)
    mapper.add_argument("--set-sha256", required=True)
    mapper.add_argument("--device-title", required=True)
    mapper.add_argument("--execute", action="store_true")
    mapper_tab = ax_sub.add_parser(
        "live-mapper-tab",
        help="observe the passive Live view around one Tab delivered to the same PID",
    )
    mapper_tab.add_argument("--pid", type=int)
    mapper_tab.add_argument("--set", type=Path, required=True)
    mapper_tab.add_argument("--set-sha256")
    mapper_tab.add_argument("--mapper-window-title")
    mapper_tab.add_argument("--process-launch-date")
    mapper_tab.add_argument(
        "--launcher-receipt",
        type=Path,
        help="derive exact Set and Live process pins from a successful v2 launch receipt",
    )
    mapper_tab.add_argument("--execute", action="store_true")
    ax_verify = ax_sub.add_parser(
        "verify-studio-capture",
        help="assert exact Studio Capture switch values from three saved AX snapshots",
    )
    ax_verify.add_argument("before", type=Path)
    ax_verify.add_argument("isolated", type=Path)
    ax_verify.add_argument("restored", type=Path)
    ax_verify.add_argument("--expected-bundle-id", required=True)
    ax_verify.add_argument(
        "--max-age-seconds",
        type=float,
        help="require all snapshots to be no older than this at verification time",
    )
    settings_tab = ax_sub.add_parser(
        "live-settings-tab",
        help="inspect or explicitly open Settings on Live's Tempo & MIDI tab",
    )
    settings_tab.add_argument("--pid", type=int, required=True)
    settings_tab.add_argument("--expected-bundle-id", required=True)
    settings_tab.add_argument("--window-title", required=True)
    settings_tab.add_argument(
        "--expected-generation",
        help="process generation token from a prior read-only inspection; required with --execute or --beta-target",
    )
    settings_tab.add_argument(
        "--beta-target",
        action="store_true",
        help="opt in to exact Beta app/process/Set identity when another Live edition shares the bundle ID",
    )
    settings_tab.add_argument("--expected-app-bundle-path")
    settings_tab.add_argument("--expected-executable-path")
    settings_tab.add_argument("--expected-document-url")
    settings_tab.add_argument("--expected-set-sha256")
    settings_tab.add_argument(
        "--execute",
        action="store_true",
        help="activate the exact visible Live window, open Settings, and press the Tempo & MIDI tab",
    )
    lifecycle = ax_sub.add_parser(
        "live-set-lifecycle",
        help="inspect or explicitly save, quit and reopen one exact Live Set",
    )
    lifecycle.add_argument("--pid", type=int)
    lifecycle.add_argument("--expected-bundle-id")
    lifecycle.add_argument("--source-set", type=Path)
    lifecycle.add_argument("--source-sha256")
    lifecycle.add_argument("--expected-generation", type=int)
    lifecycle.add_argument("--save-intent", type=Path)
    lifecycle.add_argument("--save-intent-sha256")
    lifecycle.add_argument("--save-result", type=Path)
    lifecycle.add_argument("--save-result-sha256")
    lifecycle.add_argument("--confirm-no-edits-since-save", action="store_true")
    lifecycle.add_argument("--destination-set", type=Path)
    lifecycle.add_argument(
        "--app", type=Path, help="exact Live.app bundle URL for reopen"
    )
    lifecycle.add_argument(
        "--execute",
        action="store_true",
        help="perform guarded Save As, Quit and LaunchServices reopen; default only inspects",
    )
    lifecycle.add_argument(
        "--stop-before-reopen",
        action="store_true",
        help="save and quit, then return a saved-and-quit receipt without reopening",
    )
    lifecycle.add_argument(
        "--resume-receipt",
        type=Path,
        help="inspect or explicitly reopen a paused receipt; excludes Save As options",
    )
    lifecycle.add_argument(
        "--receipt-sha256",
        help="reviewed SHA-256 of exact paused receipt bytes",
    )
    lifecycle.add_argument(
        "--cold-reopen",
        action="store_true",
        help="guard and reopen the same saved Set in a new Live process",
    )
    set_open = ax_sub.add_parser(
        "live-set-open",
        help="inspect or explicitly open a pinned existing Set in the same Live process",
    )
    set_open.add_argument("--pid", required=True, type=int)
    set_open.add_argument("--expected-bundle-id", required=True)
    set_open.add_argument("--source-set", required=True, type=Path)
    set_open.add_argument("--destination-set", required=True, type=Path)
    set_open.add_argument("--source-sha256", required=True)
    set_open.add_argument("--destination-sha256", required=True)
    set_open.add_argument("--app", required=True, type=Path)
    set_open.add_argument("--save-owned-source", action="store_true")
    set_open.add_argument("--backup-root", type=Path)
    set_open.add_argument(
        "--reconcile-pending-open",
        action="store_true",
        help="save once in the exact already-open Save Changes dialog and observe its original pending Open",
    )
    set_open.add_argument(
        "--expected-generation",
        type=int,
        help="Live process generation from a fresh read-only inspection; required for dialog reconciliation or exact File-menu cancellation",
    )
    set_open.add_argument(
        "--cancel-selected-file-menu",
        action="store_true",
        help="cancel exactly one freshly observed selected File menu, then observe only the already-issued Open",
    )
    set_open.add_argument(
        "--observe-original-pending-open",
        action="store_true",
        help="required with --cancel-selected-file-menu; never issues or retries Open",
    )
    set_open.add_argument("--original-open-receipt", type=Path)
    set_open.add_argument("--original-open-receipt-sha256")
    set_open.add_argument("--preflight-receipt", type=Path)
    set_open.add_argument("--preflight-receipt-sha256")
    set_open.add_argument(
        "--attempt-marker",
        type=Path,
        help="exclusive private path consumed before the single AXCancel; an existing marker refuses retry",
    )
    set_open.add_argument("--execute", action="store_true")
    save_readiness = ax_sub.add_parser(
        "live-save-readiness",
        help="inspect whether Save Live Set is enabled for one exact Live Set, then close File menu",
    )
    save_readiness.add_argument("--pid", required=True, type=int)
    save_readiness.add_argument("--expected-bundle-id", required=True)
    save_readiness.add_argument("--set", required=True, type=Path)
    save_readiness.add_argument("--sha256", required=True)
    save_readiness.add_argument("--app", required=True, type=Path)
    save_readiness.add_argument(
        "--allow-ui-activation",
        action="store_true",
        help="authorize activating Live and opening/cancelling its File menu",
    )
    save_as = ax_sub.add_parser(
        "live-set-save-as",
        help="preserve an owned Set through one same-process Save As without quit/reopen",
    )
    save_as.add_argument("--pid", required=True, type=int)
    save_as.add_argument("--expected-bundle-id", required=True)
    save_as.add_argument("--source-set", required=True, type=Path)
    save_as.add_argument("--source-sha256", required=True)
    save_as.add_argument("--destination-directory", required=True, type=Path)
    save_as.add_argument("--destination-filename", required=True)
    save_as.add_argument("--expected-final-set", required=True, type=Path)
    save_as.add_argument("--app", required=True, type=Path)
    save_as.add_argument("--backup-root", required=True, type=Path)
    save_as.add_argument("--project-required-dialog", action="store_true")
    save_as.add_argument("--execute", action="store_true")
    midi_sync = ax_sub.add_parser(
        "live-midi-sync",
        help="inspect or explicitly isolate and restore exact MIDI Output Sync controls",
    )
    midi_sync.add_argument("--pid", type=int, required=True)
    midi_sync.add_argument("--expected-bundle-id", required=True)
    midi_sync.add_argument("--expected-count", type=int, required=True)
    midi_sync.add_argument("--baseline", type=Path)
    midi_sync.add_argument(
        "--historical-current-inventory",
        type=Path,
        help="fresh complete v2 inventory authorizing restore from an expired original baseline",
    )
    midi_sync.add_argument(
        "--out", type=Path, help="new baseline JSON path in inspect mode"
    )
    midi_sync.add_argument(
        "--receipt", type=Path, help="new structured receipt path in execute mode"
    )
    midi_sync.add_argument("--action", dest="operation", choices=("isolate", "restore"))
    midi_sync.add_argument(
        "--execute",
        action="store_true",
        help="allow the selected isolate/restore action",
    )
    midi_sync.add_argument("--max-baseline-age-seconds", type=float, default=300.0)
    midi_inputs = ax_sub.add_parser(
        "live-midi-inputs",
        help="inspect or explicitly isolate and restore MIDI input Track, Sync and Remote Control flags",
    )
    midi_inputs.add_argument("--pid", type=int, required=True)
    midi_inputs.add_argument("--expected-bundle-id", required=True)
    midi_inputs.add_argument("--expected-count", type=int, required=True)
    midi_inputs.add_argument("--baseline", type=Path)
    midi_inputs.add_argument(
        "--historical-current-inventory",
        type=Path,
        help="fresh complete inventory authorizing restore from an expired original baseline",
    )
    midi_inputs.add_argument(
        "--out", type=Path, help="new baseline JSON path in inspect mode"
    )
    midi_inputs.add_argument(
        "--receipt", type=Path, help="new structured receipt path in execute mode"
    )
    midi_inputs.add_argument(
        "--action", dest="operation", choices=("isolate", "restore")
    )
    midi_inputs.add_argument(
        "--execute",
        action="store_true",
        help="allow the selected isolate/restore action",
    )
    midi_inputs.add_argument("--max-baseline-age-seconds", type=float, default=300.0)
    midi_combined = ax_sub.add_parser(
        "live-midi-combined-restore",
        help="preview or explicitly restore approved input Track and output Sync flags together",
    )
    midi_combined.add_argument("--pid", type=int, required=True)
    midi_combined.add_argument("--expected-bundle-id", required=True)
    midi_combined.add_argument("--expected-input-count", type=int, required=True)
    midi_combined.add_argument("--expected-output-count", type=int, required=True)
    midi_combined.add_argument(
        "--approve-description",
        action="append",
        required=True,
        help="exact originally-On input Track or output Sync description approved for this restore; repeat per target",
    )
    midi_combined.add_argument("--input-baseline", type=Path, required=True)
    midi_combined.add_argument("--sync-baseline", type=Path, required=True)
    midi_combined.add_argument("--current-inventory", type=Path, required=True)
    midi_combined.add_argument("--receipt", type=Path)
    midi_combined.add_argument(
        "--execute",
        action="store_true",
        help="allow the explicitly approved combined restore actions",
    )
    midi_combined.add_argument("--max-baseline-age-seconds", type=float, default=300.0)
    live_transport = ax_sub.add_parser(
        "live-transport",
        help="inspect or explicitly control one exact Live Set or window",
    )
    live_transport.add_argument("--pid", required=True, type=int)
    live_transport.add_argument("--expected-bundle-id", required=True)
    live_transport.add_argument("--set", dest="set_path", required=True, type=Path)
    live_transport.add_argument(
        "--action",
        dest="operation",
        choices=("play", "stop", "focus-window", "position-window"),
    )
    live_transport.add_argument("--play-for-seconds", type=int)
    live_transport.add_argument("--expected-output-count", type=int)
    live_transport.add_argument("--receipt", type=Path)
    live_transport.add_argument(
        "--attempt-id",
        help="caller-reserved canonical UUID for one explicit Play/Stop attempt",
    )
    live_transport.add_argument(
        "--pending-ack",
        type=Path,
        help="require a caller acknowledgment of the launch-ready pending Play receipt before the native helper starts",
    )
    live_transport.add_argument(
        "--pending-ack-timeout-seconds", type=float, default=10.0
    )
    live_transport.add_argument(
        "--window-identity", help="exact CFHash identity from a fresh AX snapshot"
    )
    live_transport.add_argument("--expected-generation", type=int)
    live_transport.add_argument("--snapshot-observed-at-utc")
    live_transport.add_argument("--snapshot-launch-date")
    live_transport.add_argument("--preflight-receipt", type=Path)
    live_transport.add_argument("--preflight-sha256")
    live_transport.add_argument("--position-x", type=float)
    live_transport.add_argument("--position-y", type=float)
    live_transport.add_argument(
        "--execute",
        action="store_true",
        help="allow the selected bounded Play or Stop action",
    )
    runtime = commands.add_parser("runtime", help="discover existing local runtimes")
    runtime_sub = runtime.add_subparsers(dest="action", required=True)
    node = runtime_sub.add_parser(
        "node", help="locate and verify an existing Node.js executable"
    )
    node.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    node.add_argument(
        "--app",
        type=Path,
        help="Ableton Live.app or Max.app bundle to check after PATH (default: Ableton Live 12 Beta)",
    )
    env = commands.add_parser(
        "env", help="check Node, Python, pinned Ruff, and Ableton Live 12 Beta"
    )
    env_sub = env.add_subparsers(dest="action", required=True)
    env_check = env_sub.add_parser(
        "check",
        help="print path and version of each component; exit 2 naming any missing one",
    )
    env_check.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    env_check.add_argument(
        "--live-app",
        type=Path,
        help="Ableton Live 12 Beta.app bundle to read (default: /Applications/Ableton Live 12 Beta.app)",
    )
    env_check.add_argument(
        "--search-path",
        help="PATH value for node, python3, and ruff-0.17.3 lookup (default: current PATH)",
    )
    window = commands.add_parser(
        "window", help="capture one exact visible macOS window without UI actions"
    )
    window_sub = window.add_subparsers(dest="action", required=True)
    window_capture = window_sub.add_parser(
        "capture", help="save a PNG of one exact PID-owned window title"
    )
    window_capture.add_argument("--pid", type=int, required=True)
    window_capture.add_argument("--window-title", required=True)
    window_capture.add_argument("--out", required=True, type=Path)
    wait = commands.add_parser(
        "wait", help="wait once for a process, file, or loopback port, with a deadline"
    )
    wait_sub = wait.add_subparsers(dest="action", required=True)
    wait_process = wait_sub.add_parser(
        "process", help="wait for a pid to start or end (observation only)"
    )
    wait_mode = wait_process.add_mutually_exclusive_group(required=True)
    wait_mode.add_argument(
        "--start", action="store_true", help="a pid that is free now becomes a process"
    )
    wait_mode.add_argument(
        "--end", action="store_true", help="the pinned pid and start time stop running"
    )
    wait_process.add_argument("--pid", type=parse_pid, required=True)
    wait_process.add_argument(
        "--start-time",
        type=parse_start_time,
        help="ps lstart of the process to pin, with --end (default: captured at first observation)",
    )
    wait_process.add_argument(
        "--timeout-seconds",
        type=parse_deadline,
        required=True,
        help="required deadline in seconds",
    )
    wait_process.add_argument(
        "--poll-seconds", type=parse_poll, default=DEFAULT_POLL_SECONDS
    )
    wait_file = wait_sub.add_parser("file", help="wait for a regular file to exist")
    wait_file.add_argument("--path", required=True, type=Path)
    wait_file.add_argument(
        "--json",
        dest="expect_json",
        action="store_true",
        help="also require a complete, strict JSON document",
    )
    wait_file.add_argument(
        "--timeout-seconds",
        type=parse_deadline,
        required=True,
        help="required deadline in seconds",
    )
    wait_file.add_argument(
        "--poll-seconds", type=parse_poll, default=DEFAULT_POLL_SECONDS
    )
    wait_port = wait_sub.add_parser(
        "port", help="wait for 127.0.0.1 to accept a TCP connection"
    )
    wait_port.add_argument("--port", type=parse_port, required=True)
    wait_port.add_argument(
        "--timeout-seconds",
        type=parse_deadline,
        required=True,
        help="required deadline in seconds",
    )
    wait_port.add_argument(
        "--poll-seconds", type=parse_poll, default=DEFAULT_POLL_SECONDS
    )
    ableton = commands.add_parser(
        "ableton", help="inspect one explicitly selected Ableton Live Set"
    )
    ableton_sub = ableton.add_subparsers(dest="action", required=True)
    set_refs = ableton_sub.add_parser(
        "inspect-set-device-refs",
        help="report saved FileRef paths and local AMXD hashes without changing the Set",
    )
    set_refs.add_argument(
        "path",
        type=Path,
        help="one selected gzip-compressed .als file; no directory scan",
    )
    set_refs.add_argument(
        "--allow-empty-preset-refs",
        action="store_true",
        help="accept only exact empty FileRefs under AbletonDefaultPresetRef preset ancestry",
    )
    set_refs.add_argument(
        "--expect-amxd-path",
        type=Path,
        help="require the Set's sole distinct AMXD FileRef to resolve to this exact file",
    )
    set_refs.add_argument(
        "--expect-amxd-sha256",
        help="require the expected and referenced AMXD bytes to match this SHA-256",
    )
    set_state = ableton_sub.add_parser(
        "inspect-set-device-state",
        help="read a named blob state from one exact saved Set device instance",
    )
    set_state.add_argument(
        "path", type=Path, help="one selected gzip-compressed .als file"
    )
    set_state.add_argument("--track-id", required=True, help="exact Ableton track Id")
    set_state.add_argument(
        "--device-id", required=True, help="device Id within the selected track"
    )
    set_state.add_argument(
        "--device-path", required=True, help="full XML element path from reader output"
    )
    set_state.add_argument(
        "--named-state", required=True, help="exact JSON object key in the device blob"
    )
    ableton_sub.add_parser(
        "list-set-device-state-targets",
        help="list exact track/device XML identities and saved local references",
    ).add_argument("path", type=Path, help="one selected gzip-compressed .als file")
    copy_ref = ableton_sub.add_parser(
        "copy-with-device-ref",
        help="preview or create a sibling Set by replacing one exact device reference",
    )
    copy_ref.add_argument("source", type=Path)
    copy_ref.add_argument("destination", type=Path)
    copy_ref.add_argument("--source-sha256", required=True)
    copy_ref.add_argument("--old-amxd", type=Path, required=True)
    copy_ref.add_argument("--old-sha256", required=True)
    copy_ref.add_argument("--new-amxd", type=Path, required=True)
    copy_ref.add_argument("--new-sha256", required=True)
    copy_ref.add_argument(
        "--expected-occurrences",
        type=int,
        choices=range(1, 17),
        default=1,
        help="exact number of FileRefs matching --old-amxd to replace (1–16; default 1)",
    )
    copy_ref.add_argument(
        "--diagnostic-sibling-bundle",
        action="store_true",
        help="diagnostic only: preserve raw relative prefix and replace safe sibling-bundle tail; relative base/resolution unverified",
    )
    copy_ref.add_argument("--execute", action="store_true")
    worktree = commands.add_parser(
        "worktree", help="track local ownership and guarded post-merge cleanup"
    )
    worktree_sub = worktree.add_subparsers(dest="action", required=True)
    wt_start = worktree_sub.add_parser(
        "start", help="create and register a named Git worktree"
    )
    wt_start.add_argument("--repository", required=True, type=Path)
    wt_start.add_argument("--worktree", required=True, type=Path)
    wt_start.add_argument("--branch", required=True)
    wt_start.add_argument("--base", required=True)
    wt_register = worktree_sub.add_parser(
        "register", help="register an existing named Git worktree"
    )
    wt_register.add_argument("--repository", required=True, type=Path)
    wt_register.add_argument("--worktree", required=True, type=Path)
    for command in (wt_start, wt_register):
        command.add_argument("--owner-chat", required=True)
        command.add_argument("--story", required=True)
        command.add_argument("--plan", required=True)
    wt_register.add_argument("--pr", default="")
    for action in ("update", "release", "cleanup", "finish"):
        command = worktree_sub.add_parser(
            action,
            help=(
                "record PR, release and clean up in one guarded step"
                if action == "finish"
                else None
            ),
        )
        command.add_argument("--worktree", required=True, type=Path)
        command.add_argument("--owner-chat", required=True)
        if action == "update":
            command.add_argument("--pr")
            command.add_argument("--plan")
        if action == "finish":
            command.add_argument("--pr", required=True)
    wt_sweep = worktree_sub.add_parser(
        "sweep",
        help="remove merged, clean, idle registered worktrees (dry run by default)",
    )
    wt_sweep.add_argument("--apply", action="store_true")
    wt_sweep.add_argument(
        "--idle-days",
        type=float,
        default=None,
        help="minimum idle days (default 3; 0 when --owner or --worktree is given)",
    )
    wt_sweep.add_argument(
        "--owner",
        action="append",
        help="only registered worktrees of this owner chat (repeatable)",
    )
    wt_sweep.add_argument(
        "--worktree",
        action="append",
        type=Path,
        help="only this registered worktree path (repeatable)",
    )
    wt_sweep.add_argument(
        "--approved",
        type=Path,
        metavar="FILE",
        help="JSON list of approved removals (entries from a dry run's "
        "removable.entries); required with --apply",
    )
    wt_prune = worktree_sub.add_parser(
        "prune",
        help="drop registry entries whose directory and git worktree record are gone (dry run by default)",
    )
    wt_prune.add_argument("--apply", action="store_true")
    worktree_sub.add_parser("audit", help="read-only inventory of registered worktrees")
    pr = commands.add_parser(
        "pr", help="check pull-request readiness or explicitly merge a reviewed head"
    )
    pr_sub = pr.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("plan-check", "validate local policy, evidence, and plan declarations"),
        ("evidence-pack", "assemble evidence from an explicit list of local receipts"),
        ("review-ready", "compare declarations with a read-only GitHub PR snapshot"),
        (
            "check-applicability",
            "collect candidate required-check N/A evidence (read-only)",
        ),
        ("merge", "explicitly merge one reviewed exact head after fresh gate checks"),
    ):
        command = pr_sub.add_parser(action, help=help_text)
        if action == "evidence-pack":
            command.add_argument("--policy", required=True, type=Path)
            command.add_argument("--manifest", required=True, type=Path)
            command.add_argument("--plan", required=True, type=Path)
            command.add_argument("--out", required=True, type=Path)
        elif action != "check-applicability":
            command.add_argument("--policy", required=True, type=Path)
            command.add_argument("--evidence", required=True, type=Path)
            command.add_argument("--plan", required=True, type=Path)
        if action in ("review-ready", "merge"):
            command.add_argument("--repo", required=True)
            command.add_argument("--number", required=True, type=int)
        if action == "check-applicability":
            command.add_argument("--repo", required=True)
            command.add_argument("--number", required=True, type=int)
            command.add_argument("--expected-head", required=True)
            command.add_argument("--expected-base", required=True)
            command.add_argument("--expected-head-tree", required=True)
            command.add_argument("--body-sha256", required=True)
            command.add_argument("--expected-policy-sha256", required=True)
            command.add_argument("--expected-evidence-sha256", required=True)
            command.add_argument("--expected-plan-sha256", required=True)
        if action == "merge":
            command.add_argument("--expected-head", required=True)
            command.add_argument("--expected-base", required=True)
            command.add_argument("--expected-tree", required=True)
            command.add_argument("--expected-head-tree", required=True)
            command.add_argument("--body-sha256", required=True)
            command.add_argument("--expected-policy-sha256", required=True)
            command.add_argument("--expected-evidence-sha256", required=True)
            command.add_argument("--expected-plan-sha256", required=True)
            command.add_argument("--review-reference")
            command.add_argument("--decision-reference")
            command.add_argument("--decision-sha256")
            command.add_argument("--operator-assertion", required=True)
            command.add_argument("--dry-run", action="store_true")
    test = commands.add_parser(
        "test", help="run one test command and print only a verified summary"
    )
    test_sub = test.add_subparsers(dest="action", required=True)
    test_run = test_sub.add_parser(
        "run",
        help="run a pytest, unittest, or node --test command after --",
    )
    test_run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    test_run.add_argument("--lines", type=int, default=DEFAULT_LINES)
    test_run.add_argument("command", nargs=argparse.REMAINDER)
    state = pr_sub.add_parser(
        "state",
        help="read-only one-line PR state, required-check counts, and unresolved threads",
    )
    state.add_argument("numbers", nargs="+", type=int, metavar="N")
    state.add_argument(
        "-R", "--repo", default=None, help="owner/name; default: current repository"
    )
    state.add_argument("--json", action="store_true", help="print full values as JSON")
    from .harness_control import register_cli

    register_cli(commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.group == "test" and args.action == "run":
            if not args.command or args.command[0] != "--":
                raise ValueError("put -- before the test command")
            code, report = run_tests(
                args.command[1:], timeout=args.timeout, lines=args.lines
            )
            print(report)
            return code
        if args.group == "ax" and args.action == "live-amxd-placement":
            from . import live_amxd_placement

            if args.placement_action == "prepare":
                if (
                    not args.inventory.is_absolute()
                    or args.inventory.is_symlink()
                    or not args.inventory.is_file()
                ):
                    raise ValueError(
                        "--inventory must be an absolute regular file without links"
                    )
                inventory_raw = args.inventory.read_bytes()
                if hashlib.sha256(inventory_raw).hexdigest() != args.inventory_sha256:
                    raise ValueError("inventory file SHA-256 mismatch")

                def unique_pairs(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("inventory has a duplicate filename")
                        result[key] = value
                    return result

                file_inventory = json.loads(
                    inventory_raw, object_pairs_hook=unique_pairs
                )
                if not isinstance(file_inventory, dict):
                    raise ValueError(
                        "inventory must be a flat filename-to-SHA-256 object"
                    )
                pins = {
                    "live_pid": args.live_pid,
                    "live_generation_us": args.live_generation_us,
                    "set_path": str(args.set),
                    "set_sha256": args.set_sha256,
                    "artifact_path": str(args.artifact),
                    "package_sha256": args.artifact_sha256,
                    "files": file_inventory,
                    "finder_pid": args.finder_pid,
                    "finder_window_id": args.finder_window_id,
                    "track_ordinal_one_based": args.track_ordinal,
                    "track_title": args.track_title,
                    "track_count": args.track_count,
                    "arm_evidence_path": str(args.arm_evidence)
                    if args.arm_evidence
                    else "",
                    "arm_evidence_sha256": args.arm_evidence_sha256 or "",
                }
                _json_out(live_amxd_placement.prepare(pins, args.out))
                return 0
            result = live_amxd_placement.dispatch(
                args.run,
                args.prepared_digest,
                confirm=args.confirm,
                target_reviewed=args.review_target_footer,
                source_reviewed=args.review_source_label_icon,
                arm_history_reviewed=args.review_arm_history,
            )
            _json_out(result)
            return 0 if result.get("status") == "posted" else 2
        if args.group == "worktree":
            from . import worktrees

            if args.action == "start":
                result = worktrees.start(
                    args.repository,
                    args.worktree,
                    args.branch,
                    args.base,
                    args.owner_chat,
                    args.story,
                    args.plan,
                )
                hint = worktrees.merged_owner_hint(args.owner_chat, args.worktree)
                if hint:
                    print(hint, file=sys.stderr)
            elif args.action == "register":
                result = worktrees.register(
                    args.repository,
                    args.worktree,
                    args.owner_chat,
                    args.story,
                    args.plan,
                    args.pr,
                )
            elif args.action == "update":
                result = worktrees.update(
                    args.worktree, args.owner_chat, args.pr, args.plan
                )
            elif args.action == "release":
                result = worktrees.release(args.worktree, args.owner_chat)
            elif args.action == "cleanup":
                result = worktrees.cleanup(args.worktree, args.owner_chat)
            elif args.action == "finish":
                result = worktrees.finish(args.worktree, args.owner_chat, args.pr)
            elif args.action == "sweep":
                approved = (
                    worktrees.load_approved(args.approved)
                    if args.approved is not None
                    else None
                )
                result = worktrees.sweep(
                    args.apply,
                    args.idle_days,
                    args.owner or (),
                    args.worktree or (),
                    approved=approved,
                )
            elif args.action == "prune":
                result = worktrees.prune(args.apply)
            else:
                result = worktrees.audit()
            _json_out(result)
            return 0
        if args.group == "pr":
            from . import pr_merge, pr_readiness

            if args.action == "state":
                from .pr_state import run as run_pr_state

                return run_pr_state(args.numbers, args.repo, args.json)
            if args.action == "evidence-pack":
                from .pr_evidence_pack import pack

                result = pack(args.policy, args.manifest, args.plan, args.out)
                code = 0
            elif args.action == "plan-check":
                result, code = pr_readiness.plan_check(
                    args.policy, args.evidence, args.plan
                )
            elif args.action == "review-ready":
                result, code = pr_readiness.review_ready(
                    args.repo,
                    args.number,
                    args.policy,
                    args.evidence,
                    args.plan,
                )
            elif args.action == "check-applicability":
                result = pr_merge.check_applicability_report(
                    repository=args.repo,
                    number=args.number,
                    expected_head=args.expected_head,
                    expected_base=args.expected_base,
                    expected_head_tree=args.expected_head_tree,
                    body_sha256=args.body_sha256,
                    expected_policy_sha256=args.expected_policy_sha256,
                    expected_evidence_sha256=args.expected_evidence_sha256,
                    expected_plan_sha256=args.expected_plan_sha256,
                    ports=pr_merge.GHMergePorts(args.repo, args.number),
                )
                code = 0
            else:
                result = pr_merge.merge_pr(
                    repository=args.repo,
                    number=args.number,
                    expected_head=args.expected_head,
                    expected_base=args.expected_base,
                    expected_tree=args.expected_tree,
                    expected_head_tree=args.expected_head_tree,
                    body_sha256=args.body_sha256,
                    expected_policy_sha256=args.expected_policy_sha256,
                    expected_evidence_sha256=args.expected_evidence_sha256,
                    expected_plan_sha256=args.expected_plan_sha256,
                    review_reference=args.review_reference,
                    decision_reference=args.decision_reference,
                    decision_sha256=args.decision_sha256,
                    operator_assertion=args.operator_assertion,
                    readiness=lambda: pr_readiness.review_ready(
                        args.repo,
                        args.number,
                        args.policy,
                        args.evidence,
                        args.plan,
                    )[0],
                    ports=pr_merge.GHMergePorts(args.repo, args.number),
                    dry_run=args.dry_run,
                )
                code = (
                    0 if result["status"] in ("dry_run_ready", "merged_verified") else 1
                )
            _json_out(result)
            return code
        if args.group == "harness":
            from .harness_control import run_cli

            result, code = run_cli(args)
            _json_out(result)
            return code
        if args.group == "runtime" and args.action == "node":
            from .runtime import discover_node

            result = discover_node(args.app)
            if args.json:
                _json_out(result)
            elif result["available"]:
                print(
                    f"Node {result['version']}: {result['path']} ({result['provenance']})"
                )
            else:
                print(result["error"], file=sys.stderr)
            return 0 if result["available"] else 2
        if args.group == "env" and args.action == "check":
            from .env_check import check_environment, describe_lines

            result = check_environment(
                live_app=args.live_app, search_path=args.search_path
            )
            if args.json:
                _json_out(result)
            else:
                for line in describe_lines(result):
                    print(line)
                if result.get("error"):
                    print(result["error"], file=sys.stderr)
            return 0 if result["available"] else 2
        if args.group == "window" and args.action == "capture":
            from .window_capture import capture_window

            _json_out(capture_window(args.pid, args.window_title, args.out))
            return 0
        if args.group == "wait":
            from .wait import run_wait

            result, code = run_wait(args)
            _json_out(result)
            return code
        if args.group == "ableton" and args.action == "inspect-set-device-refs":
            from .ableton_set import inspect_set_device_refs

            result = inspect_set_device_refs(
                args.path,
                expected_amxd_path=args.expect_amxd_path,
                expected_amxd_sha256=args.expect_amxd_sha256,
                _allow_empty_preset_refs=args.allow_empty_preset_refs,
            )
            _json_out(result)
            return 0
        if args.group == "ableton" and args.action == "inspect-set-device-state":
            from .ableton_set_state import inspect_set_device_named_state

            result = inspect_set_device_named_state(
                args.path,
                track_id=args.track_id,
                device_id=args.device_id,
                device_path=args.device_path,
                named_state=args.named_state,
            )
            _json_out(result)
            return 0
        if args.group == "ableton" and args.action == "list-set-device-state-targets":
            from .ableton_set_state import list_set_device_named_state_targets

            _json_out(list_set_device_named_state_targets(args.path))
            return 0
        if args.group == "ableton" and args.action == "copy-with-device-ref":
            from .ableton_copy import copy_with_device_ref

            _json_out(
                copy_with_device_ref(
                    args.source,
                    args.destination,
                    source_sha256=args.source_sha256,
                    old_amxd=args.old_amxd,
                    old_sha256=args.old_sha256,
                    new_amxd=args.new_amxd,
                    new_sha256=args.new_sha256,
                    execute=args.execute,
                    diagnostic_sibling_bundle=args.diagnostic_sibling_bundle,
                    expected_occurrences=args.expected_occurrences,
                )
            )
            return 0
        if args.group == "ax" and args.action == "snapshot":
            from .ax_snapshot import snapshot

            _json_out(
                snapshot(
                    args.pid,
                    window_title=args.window_title,
                    max_elements=args.max_elements,
                    max_depth=args.max_depth,
                )
            )
            return 0
        if args.group == "ax" and args.action == "live-document-capture":
            from .live_document_capture import capture, capture_editor

            editor_pins = (
                args.expected_generation,
                args.expected_set_sha256,
                args.expected_live_version,
                args.expected_live_build,
            )
            expected_track = (
                args.expected_track_ordinal_one_based,
                args.expected_track_title,
            )
            if (expected_track[0] is None) != (expected_track[1] is None):
                raise ValueError(
                    "expected Track ordinal and title must be provided together"
                )
            if args.observe_track_selection and args.editor_title is not None:
                raise ValueError(
                    "track selection observation is available only in default Set capture mode"
                )
            if args.editor_png and args.editor_title is None:
                raise ValueError("--editor-png requires --editor-title")
            if args.observe_track_selection and (
                args.expected_generation is None or args.expected_set_sha256 is None
            ):
                raise ValueError(
                    "track selection observation requires --expected-generation and --expected-set-sha256"
                )
            if expected_track[0] is not None and not args.observe_track_selection:
                raise ValueError(
                    "expected Track ordinal/title require --observe-track-selection"
                )
            if args.editor_title is None:
                if any(value is not None for value in editor_pins) and not (
                    args.observe_track_selection
                    and args.expected_live_version is None
                    and args.expected_live_build is None
                ):
                    raise ValueError("editor pins require --editor-title")
                result = capture(
                    args.pid,
                    args.set,
                    args.out,
                    observe_track_selection=args.observe_track_selection,
                    expected_generation=args.expected_generation,
                    expected_set_sha256=args.expected_set_sha256,
                    expected_track_ordinal_one_based=expected_track[0],
                    expected_track_title=expected_track[1],
                )
            else:
                if any(value is None for value in editor_pins):
                    raise ValueError(
                        "--editor-title requires expected generation, Set SHA-256, Live version and build"
                    )
                result = capture_editor(
                    args.pid,
                    args.set,
                    args.editor_title,
                    args.out,
                    expected_generation=args.expected_generation,
                    expected_set_sha256=args.expected_set_sha256,
                    expected_live_version=args.expected_live_version,
                    expected_live_build=args.expected_live_build,
                    editor_png=args.editor_png,
                )
            _json_out(result)
            return 0
        if args.group == "ax" and args.action == "live-mapper":
            from .live_mapper_gesture import launch_mapper, verify_set_file

            pinned_set = verify_set_file(args.set, args.set_sha256)
            result = launch_mapper(
                args.pid,
                set_url=pinned_set["set_url"],
                expected_set_sha256=pinned_set["sha256"],
                device_title=args.device_title,
                execute=args.execute,
            )
            _json_out(result)
            return 0
        if args.group == "ax" and args.action == "live-mapper-tab":
            from .live_mapper_gesture import (
                observe_tab,
                read_launcher_receipt,
                verify_set_file,
            )

            supplied_pins = (
                args.pid,
                args.set_sha256,
                args.mapper_window_title,
                args.process_launch_date,
            )
            if args.launcher_receipt is not None:
                pins = read_launcher_receipt(args.launcher_receipt)
                if any(value is not None for value in supplied_pins):
                    if not all(value is not None for value in supplied_pins):
                        raise ValueError(
                            "receipt mode accepts no manual pins or all four pins"
                        )
                    if supplied_pins != (
                        pins["pid"],
                        pins["set_sha256"],
                        pins["mapper_window_title"],
                        pins["process_launch_date"],
                    ):
                        raise ValueError(
                            "manual Tab pins differ from the launcher receipt"
                        )
                pid = pins["pid"]
                expected_set_sha256 = pins["set_sha256"]
                mapper_window_title = pins["mapper_window_title"]
                process_launch_date = pins["process_launch_date"]
                pinned_set = verify_set_file(args.set, expected_set_sha256)
                if pinned_set["set_url"] != pins["set_url"]:
                    raise ValueError(
                        "selected Set path differs from the launcher receipt URL"
                    )
                set_url = pins["set_url"]
            else:
                if any(value is None for value in supplied_pins):
                    raise ValueError(
                        "Tab requires --pid, --set-sha256, --mapper-window-title, and --process-launch-date or --launcher-receipt"
                    )
                pid = args.pid
                expected_set_sha256 = args.set_sha256
                mapper_window_title = args.mapper_window_title
                process_launch_date = args.process_launch_date
                pinned_set = verify_set_file(args.set, expected_set_sha256)
                set_url = pinned_set["set_url"]
            result = observe_tab(
                pid,
                set_url=set_url,
                expected_set_sha256=expected_set_sha256,
                mapper_window_title=mapper_window_title,
                process_launch_date=process_launch_date,
                execute=args.execute,
            )
            _json_out(result)
            return 0
        if args.group == "ax" and args.action == "verify-studio-capture":
            from .live_midi_ax import verify_studio_capture_isolation

            result = verify_studio_capture_isolation(
                args.before,
                args.isolated,
                args.restored,
                expected_bundle_id=args.expected_bundle_id,
                max_age_seconds=args.max_age_seconds,
            )
            _json_out(result)
            return 0 if result["valid"] else 1
        if args.group == "ax" and args.action == "live-settings-tab":
            from .live_settings_tab import run_live_settings_tab

            result = run_live_settings_tab(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                window_title=args.window_title,
                expected_generation=args.expected_generation,
                execute=args.execute,
                beta_target=args.beta_target,
                expected_app_bundle_path=args.expected_app_bundle_path,
                expected_executable_path=args.expected_executable_path,
                expected_document_url=args.expected_document_url,
                expected_set_sha256=args.expected_set_sha256,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-set-lifecycle":
            from .live_set_lifecycle import run_lifecycle, run_resume_lifecycle

            if args.resume_receipt is not None:
                if (
                    any(
                        value is not None
                        for value in (
                            args.pid,
                            args.expected_bundle_id,
                            args.source_set,
                            args.destination_set,
                            args.app,
                            args.source_sha256,
                            args.expected_generation,
                            args.save_intent,
                            args.save_intent_sha256,
                            args.save_result,
                            args.save_result_sha256,
                        )
                    )
                    or args.stop_before_reopen
                    or args.cold_reopen
                    or args.confirm_no_edits_since_save
                ):
                    raise ValueError(
                        "resume accepts only receipt path, SHA-256 and optional --execute"
                    )
                result = run_resume_lifecycle(
                    args.resume_receipt,
                    receipt_sha256=args.receipt_sha256,
                    execute=args.execute,
                )
            else:
                if args.receipt_sha256 is not None:
                    raise ValueError("--receipt-sha256 requires --resume-receipt")
                if args.cold_reopen:
                    from .live_set_lifecycle import run_cold_reopen

                    if args.destination_set is not None or args.stop_before_reopen:
                        raise ValueError(
                            "--cold-reopen excludes destination and pause modes"
                        )
                    if any(
                        value is None
                        for value in (
                            args.pid,
                            args.expected_bundle_id,
                            args.source_set,
                            args.app,
                            args.source_sha256,
                            args.expected_generation,
                        )
                    ):
                        raise ValueError(
                            "--cold-reopen requires exact PID, bundle, Set, app, source SHA-256 and launch generation"
                        )
                    result = run_cold_reopen(
                        args.pid,
                        expected_bundle_id=args.expected_bundle_id,
                        source_set=args.source_set,
                        app_bundle=args.app,
                        source_sha256=args.source_sha256,
                        expected_generation=args.expected_generation,
                        save_intent=args.save_intent,
                        save_intent_sha256=args.save_intent_sha256,
                        save_result=args.save_result,
                        save_result_sha256=args.save_result_sha256,
                        confirm_no_edits_since_save=args.confirm_no_edits_since_save,
                        execute=args.execute,
                    )
                    _json_out(result)
                    return 1 if result.get("status") == "stopped" else 0
                if (
                    args.source_sha256 is not None
                    or args.expected_generation is not None
                    or args.save_intent is not None
                    or args.save_intent_sha256 is not None
                    or args.save_result is not None
                    or args.save_result_sha256 is not None
                    or args.confirm_no_edits_since_save
                ):
                    raise ValueError(
                        "--source-sha256 and --expected-generation require --cold-reopen"
                    )
                result = run_lifecycle(
                    args.pid,
                    expected_bundle_id=args.expected_bundle_id,
                    source_set=args.source_set,
                    destination_set=args.destination_set,
                    app_bundle=args.app,
                    execute=args.execute,
                    stop_before_reopen=args.stop_before_reopen,
                )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-set-open":
            from .live_set_open import run_set_open

            if args.reconcile_pending_open and (
                not args.save_owned_source or args.backup_root is None
            ):
                raise ValueError(
                    "--reconcile-pending-open requires --save-owned-source and --backup-root"
                )
            if args.reconcile_pending_open and args.expected_generation is None:
                raise ValueError(
                    "--reconcile-pending-open requires --expected-generation"
                )
            cancel_mode = (
                args.cancel_selected_file_menu or args.observe_original_pending_open
            )
            if cancel_mode and not (
                args.cancel_selected_file_menu
                and args.observe_original_pending_open
                and args.expected_generation is not None
                and args.original_open_receipt is not None
                and args.original_open_receipt_sha256 is not None
                and args.attempt_marker is not None
            ):
                raise ValueError(
                    "File-menu cancellation requires both mode flags, generation, exact original receipt/hash, and one-use marker"
                )
            if (
                args.execute
                and cancel_mode
                and (
                    args.preflight_receipt is None
                    or args.preflight_receipt_sha256 is None
                )
            ):
                raise ValueError(
                    "File-menu cancellation execute requires reviewed preflight receipt/hash"
                )
            if (
                not args.execute
                and cancel_mode
                and (
                    args.preflight_receipt is not None
                    or args.preflight_receipt_sha256 is not None
                )
            ):
                raise ValueError(
                    "preflight receipt/hash are execute-only for File-menu cancellation"
                )
            if not cancel_mode and any(
                value is not None
                for value in (
                    args.original_open_receipt,
                    args.original_open_receipt_sha256,
                    args.preflight_receipt,
                    args.preflight_receipt_sha256,
                    args.attempt_marker,
                )
            ):
                raise ValueError(
                    "File-menu cancellation inputs require both explicit mode flags"
                )
            if (
                not args.reconcile_pending_open
                and not cancel_mode
                and args.expected_generation is not None
            ):
                raise ValueError(
                    "--expected-generation requires a supported guarded Set-open mode"
                )
            result = run_set_open(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                source_set=args.source_set,
                destination_set=args.destination_set,
                source_sha256=args.source_sha256,
                destination_sha256=args.destination_sha256,
                app_bundle=args.app,
                save_owned_source=args.save_owned_source,
                backup_root=args.backup_root,
                reconcile_pending_open=args.reconcile_pending_open,
                expected_generation=args.expected_generation,
                cancel_selected_file_menu=args.cancel_selected_file_menu,
                observe_original_pending_open=args.observe_original_pending_open,
                original_open_receipt=args.original_open_receipt,
                original_open_receipt_sha256=args.original_open_receipt_sha256,
                preflight_receipt=args.preflight_receipt,
                preflight_receipt_sha256=args.preflight_receipt_sha256,
                attempt_marker=args.attempt_marker,
                execute=args.execute,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-save-readiness":
            from .live_save_readiness import inspect_live_save_readiness

            result = inspect_live_save_readiness(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                set_path=args.set,
                set_sha256=args.sha256,
                app_bundle=args.app,
                allow_ui_activation=args.allow_ui_activation,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-set-save-as":
            from .live_set_save_as import run_set_save_as

            result = run_set_save_as(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                source_set=args.source_set,
                source_sha256=args.source_sha256,
                destination_directory=args.destination_directory,
                destination_filename=args.destination_filename,
                expected_final_set=args.expected_final_set,
                app_bundle=args.app,
                backup_root=args.backup_root,
                project_required_dialog=args.project_required_dialog,
                execute=args.execute,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-midi-sync":
            from .live_midi_sync_control import run_live_midi_sync

            if args.execute and args.out is not None:
                raise ValueError(
                    "--out is for inspect mode; use --receipt with --execute"
                )
            if not args.execute and (
                args.operation is not None
                or args.baseline is not None
                or args.receipt is not None
                or args.historical_current_inventory is not None
            ):
                raise ValueError(
                    "--action, --baseline, --receipt and --historical-current-inventory require --execute"
                )
            if (
                args.historical_current_inventory is not None
                and args.operation != "restore"
            ):
                raise ValueError(
                    "--historical-current-inventory is valid only with --action restore"
                )
            result = run_live_midi_sync(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                expected_count=args.expected_count,
                action=args.operation,
                baseline_path=args.baseline,
                output_path=args.receipt if args.execute else args.out,
                execute=args.execute,
                max_baseline_age_seconds=args.max_baseline_age_seconds,
                historical_current_path=args.historical_current_inventory,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-midi-inputs":
            from .live_midi_inputs_control import run_live_midi_inputs

            if args.execute and args.out is not None:
                raise ValueError(
                    "--out is for inspect mode; use --receipt with --execute"
                )
            if not args.execute and (
                args.operation is not None
                or args.baseline is not None
                or args.receipt is not None
                or args.historical_current_inventory is not None
            ):
                raise ValueError(
                    "--action, --baseline, --receipt and --historical-current-inventory require --execute"
                )
            if (
                args.historical_current_inventory is not None
                and args.operation != "restore"
            ):
                raise ValueError(
                    "--historical-current-inventory is valid only with --action restore"
                )
            result = run_live_midi_inputs(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                expected_count=args.expected_count,
                action=args.operation,
                baseline_path=args.baseline,
                historical_current_path=args.historical_current_inventory,
                output_path=args.receipt if args.execute else args.out,
                execute=args.execute,
                max_baseline_age_seconds=args.max_baseline_age_seconds,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-midi-combined-restore":
            from .live_midi_combined_restore import run_combined_restore

            if not args.execute and args.receipt is not None:
                raise ValueError("--receipt requires explicit --execute")
            result = run_combined_restore(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                expected_input_count=args.expected_input_count,
                expected_output_count=args.expected_output_count,
                approved_descriptions=args.approve_description,
                input_baseline_path=args.input_baseline,
                sync_baseline_path=args.sync_baseline,
                current_inventory_path=args.current_inventory,
                receipt_path=args.receipt,
                execute=args.execute,
                max_baseline_age_seconds=args.max_baseline_age_seconds,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "ax" and args.action == "live-transport":
            from .live_transport_control import run_live_transport

            if not args.execute and args.operation not in (
                None,
                "focus-window",
                "position-window",
            ):
                raise ValueError("--action requires --execute")
            result = run_live_transport(
                args.pid,
                expected_bundle_id=args.expected_bundle_id,
                set_path=args.set_path,
                action=args.operation,
                play_for_seconds=args.play_for_seconds,
                expected_count=args.expected_output_count,
                receipt_path=args.receipt,
                pending_ack_path=args.pending_ack,
                pending_ack_timeout_seconds=args.pending_ack_timeout_seconds,
                attempt_id=args.attempt_id,
                execute=args.execute,
                window_identity=args.window_identity,
                expected_generation=args.expected_generation,
                snapshot_observed_at_utc=args.snapshot_observed_at_utc,
                snapshot_launch_date=args.snapshot_launch_date,
                preflight_receipt_path=args.preflight_receipt,
                preflight_sha256=args.preflight_sha256,
                position_x=args.position_x,
                position_y=args.position_y,
            )
            _json_out(result)
            return 1 if result["status"] == "stopped" else 0
        if args.group == "midi":
            from .midi_monitor import parse_document, write_csv, write_json

            if args.action in ("endpoints", "template"):
                from .midi_capture import endpoints, make_template

                _json_out(
                    endpoints()
                    if args.action == "endpoints"
                    else make_template(args.out, args.source)
                )
                return 0
            if args.action == "report":
                from .midi_assertions import (
                    analyze,
                    check_expectations,
                    verify_capture_receipt,
                )

                document = parse_document(args.path)
                result = {
                    "provenance": {
                        "document": str(args.path),
                        "sha256": document["document_sha256"],
                        "parser_sha256": sha256(
                            Path(__file__).with_name("midi_monitor.py").read_bytes()
                        ),
                        "midi_monitor_document_version": document["version"],
                        "event_count": len(document["events"]),
                    },
                    "analysis": analyze(document["events"]),
                }
                if args.receipt:
                    result["provenance"]["receipt"] = verify_capture_receipt(
                        args.path, document, args.receipt
                    )
                if args.expect:
                    result["assertions"] = check_expectations(
                        document["events"], json.loads(args.expect.read_text())
                    )
                if (
                    result["provenance"].get("receipt", {}).get("status")
                    == "inconclusive"
                ):
                    result["provenance"]["capture_gate"] = (
                        "inconclusive: event buffer reached its configured limit"
                    )
                    result.setdefault("assertions", {"passed": False, "checks": []})
                    result["assertions"]["passed"] = False
                _json_out(result)
                return 0 if result.get("assertions", {}).get("passed", True) else 1
            if args.action == "export":
                if args.out.exists():
                    raise ValueError("export output already exists")
                document = parse_document(args.path)
                (write_json if args.format == "json" else write_csv)(document, args.out)
                print(f"exported {len(document['events'])} events: {args.out}")
                return 0
            if args.action == "capture":
                from .midi_capture import capture

                result = capture(args.template, args.out, args.seconds, args.max_events)
                _json_out(result)
                return 1 if result["status"] != "captured" else 0
            if args.action == "loopback":
                from .midi_loopback import loopback

                result = loopback(args.out, args.timeout)
                _json_out(result)
                return 0 if result["status"] == "passed" else 1
            if args.action == "source-capture":
                from .midi_source_capture import capture_source

                result = capture_source(
                    args.out,
                    args.source_uid,
                    args.seconds,
                    args.max_events,
                    args.max_bytes,
                    on_ready=_json_line,
                )
                _json_out(result)
                return 0 if result["status"] == "captured" else 1
            if args.action == "row5-capture-play":
                from .row5_capture_play import capture_stock_random

                result = capture_stock_random(
                    pid=args.pid,
                    expected_bundle_id=args.expected_bundle_id,
                    set_path=args.set,
                    source_uid=args.source_uid,
                    expected_source_name=args.expected_source_name,
                    expected_input_count=args.expected_input_count,
                    input_route_name=args.input_route_name,
                    expected_track_name=args.expected_track_name,
                    expected_output_type=args.expected_output_type,
                    expected_output_channel=args.expected_output_channel,
                    expected_output_count=args.expected_output_count,
                    capture_out=args.capture_out,
                    transport_receipt=args.transport_receipt,
                    max_events=args.max_events,
                    max_bytes=args.max_bytes,
                )
                _json_out(result)
                return 0 if result["status"] == "captured_and_played" else 1
            if args.action == "capture-play":
                from .row5_capture_play import (
                    capture_one_case,
                    capture_one_case_preflight,
                )

                capture = (
                    capture_one_case_preflight
                    if args.profile == "one-case-preflight"
                    else capture_one_case
                )
                result = capture(
                    pid=args.pid,
                    expected_bundle_id=args.expected_bundle_id,
                    set_path=args.set,
                    source_uid=args.source_uid,
                    expected_output_count=args.expected_output_count,
                    capture_out=args.capture_out,
                    transport_receipt=args.transport_receipt,
                    max_events=args.max_events,
                    max_bytes=args.max_bytes,
                    expected_source_name=args.expected_source_name,
                    expected_input_count=args.expected_input_count,
                    input_route_name=args.input_route_name,
                    expected_track_name=args.expected_track_name,
                    expected_output_type=args.expected_output_type,
                    expected_output_channel=args.expected_output_channel,
                )
                _json_out(result)
                return 0 if result["status"] == "captured_and_played" else 1
        if args.group == "max" and args.action == "inspect":
            report = inventory(args.path)
            if args.json:
                _json_out(report)
            else:
                print(
                    f"{report['format']} {args.path}: {report['bytes']} bytes, sha256 {report['sha256']}"
                )
                print(f"archive entries: {report['entry_count']}")
                if report["graph"] is not None:
                    counts = report["graph"]["counts"]
                    print(
                        f"patchers: {counts['patchers']}, boxes: {counts['boxes']}, lines: {counts['lines']}"
                    )
                    for error in report["graph"]["errors"]:
                        print(f"graph error: {error}")
            return 1 if report["graph"] and report["graph"]["errors"] else 0
        if args.group == "max" and args.action == "extract":
            result = extract_archive(args.path, args.out)
            _json_out({"out": str(args.out), "entries": result})
            return 0
        if args.group == "max" and args.action == "validate":
            raw = args.path.read_bytes()
            fmt, entries, patch = decode_file(raw)
            if patch is None:
                raise ValueError("archive root payload is not a Max JSON patch")
            graph = graph_report(patch)
            result = {
                "path": str(args.path),
                "format": fmt,
                "entry_count": len(entries),
                **graph,
            }
            if args.native_inline_inputs:
                from .max_inline_inputs import inline_input_report

                preflight = inline_input_report(patch)
                result["native_inline_inputs"] = preflight
                result["errors"] = [*graph["errors"], *preflight["errors"]]
            if args.json:
                _json_out(result)
            else:
                counts = graph["counts"]
                print(
                    f"{fmt}: {counts['patchers']} patchers, {counts['boxes']} boxes, {counts['lines']} lines"
                )
                if args.native_inline_inputs:
                    print(
                        "native inline inputs: "
                        f"{len(preflight['checked'])} checked cords, "
                        f"{len(preflight['excluded'])} excluded cords"
                    )
                for error in result["errors"]:
                    print(f"error: {error}")
                if not result["errors"]:
                    print("OK")
            return 1 if result["errors"] else 0
        if args.group == "max" and args.action == "amxd-check":
            from .max_amxd_check import check_files

            report = check_files(args.paths)
            if args.json:
                _json_out(report)
            else:
                for item in report["files"]:
                    graph = item["graph"]
                    counts = (
                        f", {graph['patchers']} patchers, {graph['boxes']} boxes, {graph['lines']} lines"
                        if graph
                        else ""
                    )
                    print(f"{item['format'] or 'unreadable'} {item['path']}{counts}")
                    for error in item["errors"]:
                        print(f"  error: {error}")
                    for warning in item["warnings"]:
                        print(f"  warning: {warning}")
                    for info in item["info"]:
                        state = "code present" if info["code_present"] else "no code"
                        print(
                            f"  info: codebox {info['id']!r} in {info['path']} ({state})"
                        )
                summary = report["summary"]
                print(
                    f"summary: {summary['files']} files, {summary['errors']} errors, "
                    f"{summary['warnings']} warnings, {summary['codeboxes']} codeboxes"
                )
            return 1 if report["summary"]["errors"] else 0
        if args.group == "max" and args.action == "query":
            from .max_query import run_query

            code, payload = run_query(
                args.path,
                class_name=args.class_name,
                name=args.name,
                text=args.text,
                cords=args.cords,
                params=args.params,
                diff=args.diff,
                layout=args.layout,
                limit=args.limit,
                patcher_path=args.patcher_path,
            )
            if args.json:
                _json_out(payload)
            else:
                for record in payload["results"]:
                    print(record["line"])
                if payload["more"]:
                    print(f"{payload['more']} more")
            if payload["message"]:
                print(payload["message"], file=sys.stderr)
            return code
        if args.group == "max" and args.action == "package-m4l-candidate":
            from .m4l_package import package_m4l_candidate

            manifest = package_m4l_candidate(
                args.source_root,
                args.source,
                args.template,
                args.dependency_allowlist,
                args.out,
            )
            _json_out(
                {"out": str(args.out.expanduser().absolute()), "manifest": manifest}
            )
            return 0
        if args.group == "max" and args.action == "preview":
            from .max_preview import preview as max_preview

            result = max_preview(args.path, args.out)
            _json_out(result)
            return 0
        if args.group == "max" and args.action == "ref":
            from .max_ref import run_ref

            return run_ref(args.object, args.refpages, args.section)
        if args.group == "hash" and args.action == "manifest":
            result = _manifest(args.path, args.out)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            print(f"wrote {len(result['files'])} file hashes to {args.out}")
            return 0
        if args.group == "deploy" and args.action == "plan":
            output = args.out.resolve(strict=False)
            if output == args.manifest.resolve(strict=False):
                raise ValueError(
                    "plan output must not overwrite the deployment manifest"
                )
            result = make_plan(args.manifest, args.source_root, args.destination_root)
            for root_arg in (
                args.source_root.resolve(),
                args.destination_root.resolve(strict=False),
            ):
                try:
                    output.relative_to(root_arg)
                except ValueError:
                    continue
                raise ValueError(
                    "plan output must be outside source and destination roots"
                )
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            print(f"planned {len(result['files'])} files: {args.out}")
            return 0
        if args.group == "deploy" and args.action == "apply":
            receipt = apply_plan(args.plan, args.backup_root)
            print(f"applied {args.plan}; receipt: {receipt}")
            return 0
        if args.group == "deploy" and args.action == "verify":
            result = verify_plan(args.plan)
            _json_out(result)
            return 0 if result["passed"] else 1
        if args.group == "deploy" and args.action == "rollback":
            rollback(args.receipt)
            print(f"rolled back deployment: {args.receipt}")
            return 0
    except TypeError as exc:
        if args.group == "ax" and args.action == "live-amxd-placement":
            print(f"error: {exc}", file=sys.stderr)
            return 2
        raise
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
