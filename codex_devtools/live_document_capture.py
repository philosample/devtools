"""Read-only capture bundle for one exact saved Live Beta Set."""

from __future__ import annotations

import hashlib
import json
import math
import os
import plistlib
import tempfile
import time
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import ax_snapshot, live_transport_control
from .live_track_route import _utc_datetime, _validate_snapshot, _validate_transport
from .window_capture import FORMAT as WINDOW_CAPTURE_FORMAT
from .window_capture import _png_dimensions, capture_window

BETA_APP = Path("/Applications/Ableton Live 12 Beta.app")
BETA_EXEC = BETA_APP / "Contents/MacOS/Live"
_BUNDLE_ID = "com.ableton.live"
_MAX_OBSERVATION_SECONDS = 45.0
_TIMESTAMP_TOLERANCE_SECONDS = 0.001


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _valid_bounds(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        raise TypeError("window bounds are missing")
    result: dict[str, float] = {}
    for key in ("x", "y", "width", "height"):
        number = value.get(key)
        if (
            isinstance(number, bool)
            or not isinstance(number, (int, float))
            or not math.isfinite(number)
        ):
            raise ValueError("window bounds are malformed")
        result[key] = float(number)
    if result["width"] <= 0 or result["height"] <= 0:
        raise ValueError("window bounds have no area")
    return result


def _metadata(
    snapshot: dict[str, Any], *, pid: int, require_frontmost: bool = True
) -> dict[str, Any]:
    target = snapshot.get("target")
    if not isinstance(target, dict):
        raise TypeError("AX process identity is missing")
    if (
        target.get("bundle_identifier") != _BUNDLE_ID
        or target.get("bundle_path") != str(BETA_APP)
        or target.get("executable_path") != str(BETA_EXEC)
        or target.get("pid") != pid
        or (require_frontmost and target.get("frontmost") is not True)
    ):
        raise ValueError("exact foreground Live Beta identity did not verify")
    generation = target.get("process_generation")
    if type(generation) is not int or generation <= 0:
        raise ValueError("precise Live process generation is missing")
    window_id = target.get("window_id")
    if type(window_id) is not int or window_id <= 0:
        raise ValueError("exact visible CG window ID is missing")
    return {
        "generation": generation,
        "window_id": window_id,
        "bounds": _valid_bounds(target.get("window_bounds")),
    }


def _observe(
    pid: int,
    set_path: Path,
    *,
    observe_track_selection: bool = False,
    expected_generation: int | None = None,
) -> dict[str, Any]:
    start_ns = time.monotonic_ns()
    ax_wall_start = datetime.now(UTC)
    ax_kwargs: dict[str, Any] = {
        "window_title": set_path.stem,
        "max_elements": 2048,
        "max_depth": 32,
        "capture_metadata": True,
    }
    if observe_track_selection:
        ax_kwargs["observe_track_selection"] = True
    if expected_generation is not None:
        ax_kwargs["expected_live_beta_generation"] = expected_generation
    ax = ax_snapshot.snapshot(
        pid,
        **ax_kwargs,
    )
    metadata = _metadata(ax, pid=pid)
    if (
        expected_generation is not None
        and metadata["generation"] != expected_generation
    ):
        raise ValueError(
            "Live process generation differs from expected selection observation"
        )
    ax_end = time.monotonic_ns()
    ax_wall_end = datetime.now(UTC)
    transport_start = time.monotonic_ns()
    transport = live_transport_control.run_live_transport(
        pid,
        expected_bundle_id=_BUNDLE_ID,
        set_path=set_path,
        action=None,
        execute=False,
    )
    end_ns = time.monotonic_ns()
    wall_end = datetime.now(UTC)
    if (end_ns - start_ns) / 1e9 > _MAX_OBSERVATION_SECONDS:
        raise ValueError("bounded identity observation exceeded its deadline")
    flags = transport.get("transport") if isinstance(transport, dict) else None
    if not isinstance(flags, dict) or any(
        type(flags.get(k)) is not int or flags[k] != 0
        for k in ("play", "link", "arrangement_record", "session_record")
    ):
        raise ValueError("transport stopped flags must be integer zeros")
    title = _validate_transport(
        transport, pid=pid, bundle_id=_BUNDLE_ID, set_url=set_path.as_uri()
    )
    observed = _utc_datetime(
        ax.get("observed_at_utc"), field="AX observation timestamp"
    )
    if (observed - ax_wall_start).total_seconds() < -_TIMESTAMP_TOLERANCE_SECONDS or (
        observed - ax_wall_end
    ).total_seconds() > _TIMESTAMP_TOLERANCE_SECONDS:
        raise ValueError(
            "AX observation timestamp falls outside its bounded call interval"
        )
    launch, identity, window, _ = _validate_snapshot(
        ax,
        pid=pid,
        bundle_id=_BUNDLE_ID,
        set_path=set_path,
        window_title=title,
        now=wall_end,
        max_age_seconds=_MAX_OBSERVATION_SECONDS,
    )
    if ax.get("bounds", {}).get("children_unverified") is not False:
        raise ValueError("AX tree contains unverified children")
    focus = ax.get("focus_comparison")
    if not isinstance(focus, dict) or any(
        not isinstance(focus.get(key), dict)
        or focus[key].get("state") != "present"
        or focus[key].get("relation_to_selected_window") != "equal"
        for key in ("app_focused_window", "focused_ui_element_ax_window")
    ):
        raise ValueError(
            "frontmost AX focus and focused-element owner must match selected window"
        )
    if focus.get("selected_window") != {"index": window.get("index"), "title": title}:
        raise ValueError("focus comparison does not name the exact selected AX window")
    launch_date = _utc_datetime(launch, field="process launch identity")
    if not _launch_matches_generation(launch_date, metadata["generation"]):
        raise ValueError("precise process generation does not match launch date")
    # Keep observation intervals in the receipt for audit and freshness checks.
    interval = {
        "start_monotonic_ns": start_ns,
        "ax_end_monotonic_ns": ax_end,
        "transport_start_monotonic_ns": transport_start,
        "end_monotonic_ns": end_ns,
        "ax_start_utc": ax_wall_start.isoformat(),
        "ax_end_utc": ax_wall_end.isoformat(),
    }
    return {
        "ax": ax,
        "transport": transport,
        "title": title,
        "launch_date": launch,
        "window_identity": identity,
        "window": window,
        "metadata": metadata,
        "interval": interval,
    }


def _write_exclusive(directory: Path, name: str, data: bytes) -> dict[str, Any]:
    path = directory / name
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return {"path": name, "bytes": len(data), "sha256": _sha256(data)}


def _track_selection_rows(
    snapshot: dict[str, Any], window_index: int
) -> dict[str, Any]:
    """Summarize sampled AXSelected states without inferring from focus."""
    candidates: list[dict[str, Any]] = []
    mixer_ordinals: list[int] = []
    partial = False
    malformed = False

    def summary(status: str, *, reason: str | None = None) -> dict[str, Any]:
        value: dict[str, Any] = {
            "status": status,
            "candidate_count": len(candidates),
            "mixer_count": len(mixer_ordinals),
        }
        if reason is not None:
            value["reason"] = reason
        return value

    bounds = snapshot.get("bounds")
    if (
        not isinstance(bounds, dict)
        or bounds.get("truncated") is not False
        or bounds.get("windows_truncated") is not False
        or bounds.get("children_unverified") is not False
    ):
        return {"status": "partial", "candidate_count": 0, "mixer_count": 0}
    trees = snapshot.get("trees")
    if not isinstance(trees, list):
        return {"status": "malformed", "candidate_count": 0, "mixer_count": 0}
    if type(window_index) is not int or window_index < 0:
        return {"status": "malformed", "candidate_count": 0, "mixer_count": 0}
    matches = [
        tree
        for tree in trees
        if isinstance(tree, dict)
        and type(tree.get("window_index")) is int
        and tree.get("window_index") == window_index
    ]
    if not matches:
        return {"status": "missing", "candidate_count": 0, "mixer_count": 0}
    if len(matches) != 1:
        return {"status": "ambiguous", "candidate_count": 0, "mixer_count": 0}
    elements = matches[0].get("elements")
    if not isinstance(elements, list):
        return {"status": "malformed", "candidate_count": 0, "mixer_count": 0}

    for element in elements:
        if not isinstance(element, dict):
            partial = True
            continue
        attribute_errors = element.get("attribute_errors")
        if isinstance(attribute_errors, dict) and "identifier" in attribute_errors:
            # An unreadable identifier may hide a Track row or Mixer: incomplete, not skipped.
            partial = True
            continue
        identifier = element.get("identifier")
        truncated = element.get("truncated_attributes")
        if truncated is not None and not isinstance(truncated, list):
            malformed = True
        if not isinstance(identifier, str) or not identifier.startswith(
            "SessionView.Track["
        ):
            if (
                element.get("role") == "AXRow"
                and isinstance(truncated, list)
                and "identifier" in truncated
            ):
                partial = True
            continue
        is_titlebar = identifier.endswith("].TitleBar")
        is_mixer = identifier.endswith("].Mixer")
        if not (is_titlebar or is_mixer):
            if isinstance(truncated, list) and "identifier" in truncated:
                partial = True
            continue
        suffix = "].TitleBar" if is_titlebar else "].Mixer"
        index_text = identifier[len("SessionView.Track[") : -len(suffix)]
        try:
            zero_based_ordinal = int(index_text)
        except (TypeError, ValueError):
            zero_based_ordinal = -1
        if zero_based_ordinal < 0 or str(zero_based_ordinal) != index_text:
            zero_based_ordinal = -1
            malformed = True
        if is_mixer:
            mixer_ordinals.append(zero_based_ordinal + 1)
            if isinstance(truncated, list) and any(
                name in truncated for name in ("identifier", "role")
            ):
                partial = True
            if zero_based_ordinal < 0:
                malformed = True
            if element.get("role") != "AXGroup":
                if isinstance(truncated, list) and "role" in truncated:
                    partial = True
                else:
                    malformed = True
            continue
        if isinstance(truncated, list) and any(
            name in truncated for name in ("identifier", "title", "role")
        ):
            partial = True
        attribute = element.get("track_selection_attribute")
        if "track_selection_attribute" not in element:
            attribute = {"state": "missing_record"}
        elif not isinstance(attribute, dict):
            attribute = {"state": "malformed"}
        candidates.append(
            {
                "identifier": identifier,
                "role": element.get("role"),
                "title": element.get("title"),
                "ordinal_one_based": zero_based_ordinal + 1,
                "truncated_fields": truncated if isinstance(truncated, list) else [],
                "attribute_state": attribute.get("state"),
                "selected": attribute.get("selected"),
                "ax_error": attribute.get("ax_error"),
                "has_ax_error": "ax_error" in attribute,
            }
        )

    if malformed:
        return summary("malformed", reason="track title/mixer metadata is malformed")
    if not candidates:
        return summary("partial" if mixer_ordinals or partial else "missing")
    identifiers = [row["identifier"] for row in candidates]
    ordinals = [row.get("ordinal_one_based") for row in candidates]
    if any(type(ordinal) is not int or ordinal <= 0 for ordinal in ordinals):
        malformed = True
    if malformed:
        return summary(
            "malformed", reason="track title/mixer identity or role is malformed"
        )
    if len(set(identifiers)) != len(identifiers) or len(set(ordinals)) != len(ordinals):
        return summary("ambiguous", reason="duplicate title-row identity or ordinal")
    if any(type(ordinal) is not int or ordinal <= 0 for ordinal in mixer_ordinals):
        return summary("malformed", reason="mixer identity or ordinal is malformed")
    if len(set(mixer_ordinals)) != len(mixer_ordinals):
        return summary("ambiguous", reason="duplicate mixer identity or ordinal")
    candidate_ordinals = sorted(ordinals)
    if (
        not mixer_ordinals
        or sorted(mixer_ordinals) != candidate_ordinals
        or candidate_ordinals != list(range(1, len(candidates) + 1))
    ):
        partial = True
    for row in candidates:
        if row.get("role") != "AXRow" and "role" not in row["truncated_fields"]:
            malformed = True
        if (
            not isinstance(row.get("title"), str)
            and "title" not in row["truncated_fields"]
        ):
            malformed = True
        if isinstance(row.get("title"), str) and not row["title"].strip():
            malformed = True
    if malformed:
        return summary(
            "malformed", reason="title row role, title, or ordinal is malformed"
        )
    if partial:
        return summary(
            "partial", reason="title-row and mixer inventories are incomplete"
        )

    if any(row.get("attribute_state") == "missing_record" for row in candidates):
        return summary(
            "missing", reason="selected-state record is absent for a title row"
        )
    known_states = {"present", "unsupported", "no_value", "read_error", "malformed"}
    if any(not isinstance(row.get("attribute_state"), str) for row in candidates):
        return summary("malformed", reason="selected-state field is not a string")
    if any(row["attribute_state"] not in known_states for row in candidates):
        return summary("malformed", reason="selected-state field has an unknown value")
    for row in candidates:
        state = row["attribute_state"]
        if state == "present":
            if type(row.get("selected")) is not bool or row["has_ax_error"]:
                return summary("malformed", reason="selected-state fields contradict")
        elif row.get("selected") is not None:
            return summary(
                "malformed", reason="unavailable selection also carries a value"
            )
        elif state in {"unsupported", "no_value", "read_error"}:
            if type(row.get("ax_error")) is not int:
                return summary(
                    "malformed", reason="unavailable selection lacks its AX error"
                )
        elif row["has_ax_error"]:
            return summary(
                "malformed", reason="malformed selection also carries an AX error"
            )
    for state in ("unsupported", "no_value", "read_error", "malformed"):
        if any(row.get("attribute_state") == state for row in candidates):
            return summary(state)
    selected = [row for row in candidates if row["selected"] is True]
    if not selected:
        return summary("missing", reason="no regular Track row is AXSelected")
    if len(selected) != 1:
        return summary("ambiguous", reason="multiple regular Track rows are AXSelected")
    result = summary("observed")
    result["selected_track"] = {
        "ordinal_one_based": selected[0]["ordinal_one_based"],
        "title": selected[0]["title"],
        "identifier": selected[0]["identifier"],
    }
    result["_inventory"] = {
        "title_rows": [
            (row["ordinal_one_based"], row["title"], row["identifier"], row["role"])
            for row in candidates
        ],
        "mixer_ordinals": tuple(sorted(mixer_ordinals)),
    }
    return result


def _track_selection_observation(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    before_window_index: int,
    after_window_index: int,
    expected_ordinal_one_based: int | None,
    expected_title: str | None,
) -> dict[str, Any]:
    before_result = _track_selection_rows(before, before_window_index)
    after_result = _track_selection_rows(after, after_window_index)
    result: dict[str, Any] = {
        "format": "codex-devtools-track-selection-observation-v1",
        "read_only": True,
        "source_attribute": "AXSelected",
        "before": {
            key: value
            for key, value in before_result.items()
            if not key.startswith("_")
        },
        "after": {
            key: value for key, value in after_result.items() if not key.startswith("_")
        },
        "expected_track": None,
    }
    if expected_ordinal_one_based is not None and expected_title is not None:
        result["expected_track"] = {
            "ordinal_one_based": expected_ordinal_one_based,
            "title": expected_title,
        }
    failure_priority = (
        "ambiguous",
        "missing",
        "unsupported",
        "no_value",
        "read_error",
        "malformed",
        "partial",
    )
    for status in failure_priority:
        if before_result["status"] == status or after_result["status"] == status:
            result["status"] = status
            return result
    if before_result["status"] != "observed" or after_result["status"] != "observed":
        result["status"] = "unavailable"
        return result
    before_selected = before_result["selected_track"]
    after_selected = after_result["selected_track"]
    if before_selected != after_selected:
        result["status"] = "changed"
        return result
    if before_result.get("_inventory") != after_result.get("_inventory"):
        result["status"] = "inventory_changed"
        return result
    if expected_ordinal_one_based is None:
        result["status"] = "observed"
        return result
    if (
        before_selected["ordinal_one_based"] != expected_ordinal_one_based
        or before_selected["title"] != expected_title
    ):
        result["status"] = "mismatch"
        return result
    result["status"] = "verified"
    return result


def capture(
    pid: int,
    set_file: Path,
    output: Path,
    *,
    observe_track_selection: bool = False,
    expected_generation: int | None = None,
    expected_set_sha256: str | None = None,
    expected_track_ordinal_one_based: int | None = None,
    expected_track_title: str | None = None,
) -> dict[str, Any]:
    """Observe, capture, and write one exact Beta Set bundle without UI actions."""
    requested_set = set_file.expanduser()
    if not requested_set.is_absolute():
        raise ValueError("--set must be an absolute path")
    set_path = requested_set.resolve(strict=True)
    if not set_path.is_file() or set_path.suffix.lower() != ".als":
        raise ValueError("--set must name an existing .als file")
    if type(observe_track_selection) is not bool:
        raise TypeError("track selection observation flag must be boolean")
    has_expected_track = expected_track_ordinal_one_based is not None
    if has_expected_track != (expected_track_title is not None):
        raise ValueError("expected Track ordinal and title must be provided together")
    if has_expected_track and not observe_track_selection:
        raise ValueError("expected Track requires track selection observation")
    if observe_track_selection:
        if type(expected_generation) is not int or expected_generation <= 0:
            raise ValueError(
                "track selection observation requires an exact process generation"
            )
        if (
            not isinstance(expected_set_sha256, str)
            or len(expected_set_sha256) != 64
            or any(
                character not in "0123456789abcdef" for character in expected_set_sha256
            )
        ):
            raise ValueError(
                "track selection observation requires a lowercase Set SHA-256"
            )
    elif expected_generation is not None or expected_set_sha256 is not None:
        raise ValueError(
            "selection observation pins require track selection observation"
        )
    if has_expected_track and (
        type(expected_track_ordinal_one_based) is not int
        or expected_track_ordinal_one_based <= 0
        or not isinstance(expected_track_title, str)
        or not expected_track_title.strip()
        or len(expected_track_title.encode("utf-8")) > 256
    ):
        raise ValueError("expected Track ordinal/title are malformed")
    destination = output.expanduser().absolute()
    if (
        destination.exists()
        or destination.is_symlink()
        or not destination.parent.is_dir()
    ):
        raise ValueError("--out must be a new directory under an existing parent")
    set_before = set_path.read_bytes()
    if observe_track_selection and _sha256(set_before) != expected_set_sha256:
        raise ValueError(
            "saved Set bytes differ from expected selection observation SHA-256"
        )
    started = time.monotonic_ns()
    before = _observe(
        pid,
        set_path,
        observe_track_selection=observe_track_selection,
        expected_generation=expected_generation,
    )
    with tempfile.TemporaryDirectory(
        prefix=".live-document-capture-", dir=destination.parent
    ) as temp_dir:
        png_path = Path(temp_dir) / "capture.png"
        capture_started = time.monotonic_ns()
        png_receipt = capture_window(pid, before["title"], png_path)
        capture_finished = time.monotonic_ns()
        png_path = png_path.resolve(strict=True)
        pixel_width, pixel_height, png_bytes = _png_dimensions(png_path)
    after = _observe(
        pid,
        set_path,
        observe_track_selection=observe_track_selection,
        expected_generation=expected_generation,
    )
    set_after = set_path.read_bytes()
    if _sha256(set_before) != _sha256(set_after):
        raise ValueError("saved Set changed during capture")
    if observe_track_selection and _sha256(set_after) != expected_set_sha256:
        raise ValueError(
            "saved Set bytes differ from expected selection observation SHA-256"
        )
    if (
        before["title"],
        before["launch_date"],
        before["window_identity"],
        before["metadata"],
    ) != (
        after["title"],
        after["launch_date"],
        after["window_identity"],
        after["metadata"],
    ):
        raise ValueError(
            "process or exact AX/CG window identity changed during capture"
        )
    target = png_receipt.get("target")
    if (
        png_receipt.get("format") != WINDOW_CAPTURE_FORMAT
        or png_receipt.get("status") != "captured"
        or png_receipt.get("read_only") is not True
        or png_receipt.get("output") != str(png_path)
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("title") != before["title"]
        or target.get("window_id") != before["metadata"]["window_id"]
        or _valid_bounds(target.get("bounds")) != before["metadata"]["bounds"]
    ):
        raise ValueError(
            "PNG receipt does not match exact before/after AX and CG identity"
        )
    if _sha256(png_bytes) != png_receipt.get("png_sha256"):
        raise ValueError("PNG bytes do not match capture receipt hash")
    if png_receipt.get("png_bytes") != len(png_bytes):
        raise ValueError("PNG size does not match capture receipt")
    if (
        png_receipt.get("pixel_width") != pixel_width
        or png_receipt.get("pixel_height") != pixel_height
    ):
        raise ValueError("PNG dimensions do not match capture receipt")
    if (
        capture_finished - capture_started > _MAX_OBSERVATION_SECONDS * 1e9
        or time.monotonic_ns() - started > _MAX_OBSERVATION_SECONDS * 1e9
    ):
        raise ValueError("capture bundle exceeded its monotonic deadline")

    destination.mkdir(mode=0o700)
    members: dict[str, dict[str, Any]] = {}
    for name, value in (
        ("ax-before.json", before["ax"]),
        ("transport-before.json", before["transport"]),
        ("ax-after.json", after["ax"]),
        ("transport-after.json", after["transport"]),
        ("capture-receipt.json", png_receipt),
    ):
        members[name] = _write_exclusive(
            destination,
            name,
            (json.dumps(value, indent=2, sort_keys=True) + "\n").encode(),
        )
    members["capture.png"] = _write_exclusive(destination, "capture.png", png_bytes)
    manifest = {
        "format": "codex-devtools-live-document-capture-v1",
        "status": "captured",
        "read_only": True,
        "pid": pid,
        "bundle_path": str(BETA_APP),
        "executable_path": str(BETA_EXEC),
        "process_generation": before["metadata"]["generation"],
        "launch_date": before["launch_date"],
        "set_path": str(set_path),
        "set_sha256": _sha256(set_after),
        "window_title": before["title"],
        "ax_window_identity": before["window_identity"],
        "ax_window_identity_semantics": "AX CFHash identity sampled in each bounded AX observation",
        "focus_comparison": before["ax"].get("focus_comparison"),
        "window_id": before["metadata"]["window_id"],
        "window_id_semantics": "CoreGraphics window number matched from a visible layer-0 window by PID, title, and AX frame",
        "window_bounds_points": before["metadata"]["bounds"],
        "window_bounds_semantics": "AX frame in screen points checked against the PNG capture receipt bounds",
        "png_sha256": members["capture.png"]["sha256"],
        "png_pixel_dimensions": [
            png_receipt.get("pixel_width"),
            png_receipt.get("pixel_height"),
        ],
        "capture_interval_monotonic_ns": [capture_started, capture_finished],
        "before_observation_interval": before["interval"],
        "after_observation_interval": after["interval"],
        "members": members,
        "limits": [
            "observations do not establish placement, selection, authorization, visual state, occlusion, or editor association",
            "identity and state are sequential samples and do not establish uninterrupted identity/state between observations",
            "45 seconds is an observation acceptance bound, not a native action timeout",
        ],
    }
    if observe_track_selection:
        manifest["track_selection_observation"] = _track_selection_observation(
            before["ax"],
            after["ax"],
            before_window_index=before["window"].get("index"),
            after_window_index=after["window"].get("index"),
            expected_ordinal_one_based=expected_track_ordinal_one_based,
            expected_title=expected_track_title,
        )
        manifest["limits"] = [
            "capture does not establish placement, editor association, visual state, occlusion, or authorization",
            "track selection is established only when track_selection_observation.status is verified",
            "AX selection state is sampled sequentially and is not atomic",
            "capture success does not imply selected Track verification",
            "45 seconds is an observation acceptance bound, not a native action timeout",
        ]
    encoded = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    _write_exclusive(destination, "manifest.json", encoded)
    return manifest


def _strict_snapshot(
    snapshot: object,
    *,
    pid: int,
    title: str | None,
    started: datetime,
    finished: datetime,
    complete: bool,
) -> dict[str, Any]:
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format") != "codex-devtools-ax-snapshot-v1"
        or snapshot.get("status") != "observed"
        or snapshot.get("read_only") is not True
    ):
        raise ValueError("editor observation returned an unexpected AX snapshot")
    target = snapshot.get("target")
    bounds = snapshot.get("bounds")
    if (
        not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != _BUNDLE_ID
    ):
        raise ValueError("editor observation AX process identity mismatch")
    if (
        not isinstance(bounds, dict)
        or bounds.get("windows_truncated") is not False
        or bounds.get("truncated") is not False
        or bounds.get("children_unverified") is not False
    ):
        raise ValueError("editor observation AX tree is truncated or unverified")
    if title is not None and bounds.get("window_title_filter") != title:
        raise ValueError("editor observation exact title filter mismatch")
    if title is None and bounds.get("window_title_filter") is not None:
        raise ValueError("editor observation broad AX inventory was filtered")
    observed = _utc_datetime(
        snapshot.get("observed_at_utc"), field="AX observation timestamp"
    )
    if (observed - started).total_seconds() < -_TIMESTAMP_TOLERANCE_SECONDS or (
        observed - finished
    ).total_seconds() > _TIMESTAMP_TOLERANCE_SECONDS:
        raise ValueError(
            "editor observation AX timestamp falls outside its call interval"
        )
    windows = snapshot.get("windows")
    trees = snapshot.get("trees")
    if not isinstance(windows, list) or not isinstance(trees, list):
        raise TypeError("editor observation windows or AX trees are missing")
    if (
        bounds.get("windows_observed") != len(windows)
        or type(bounds.get("window_count")) is not int
        or bounds.get("window_count") < len(windows)
        or (complete and bounds.get("window_count") != len(windows))
        or (complete and len(trees) != len(windows))
    ):
        raise ValueError("editor observation AX window/tree coverage is incomplete")
    if title is not None and len(trees) != 1:
        raise ValueError(
            "exact-title AX observation must contain one complete window tree"
        )
    if complete and bounds.get("windows_truncated") is not False:
        raise ValueError("editor observation AX window inventory is truncated")
    tree_indices: set[int] = set()
    for tree in trees:
        if not isinstance(tree, dict):
            raise TypeError("editor observation AX tree is malformed")
        window_index = tree.get("window_index")
        elements = tree.get("elements")
        if type(window_index) is not int or not 0 <= window_index < len(windows):
            raise ValueError("editor observation AX tree has an invalid window index")
        if window_index in tree_indices:
            raise ValueError("editor observation AX tree window index is duplicated")
        tree_indices.add(window_index)
        if not isinstance(elements, list) or not elements:
            raise TypeError("editor observation AX tree is malformed")
        seen: set[int] = set()
        for position, element in enumerate(elements):
            if not isinstance(element, dict):
                raise TypeError("editor observation AX element is malformed")
            index, depth, role = (
                element.get("index"),
                element.get("depth"),
                element.get("role"),
            )
            if (
                type(index) is not int
                or type(depth) is not int
                or index in seen
                or depth < 0
                or not isinstance(role, str)
                or not role
                or role == "AXUnknown"
                or element.get("identity") in (None, "")
            ):
                raise ValueError(
                    "editor observation AX element identity or role is unknown"
                )
            seen.add(index)
            if position == 0 and (
                depth != 0 or "parent_index" in element or role != "AXWindow"
            ):
                raise ValueError(
                    "editor observation AX tree root does not match its window"
                )
            if role in {"AXSheet", "AXDialog", "AXSystemDialog"} or element.get(
                "subrole"
            ) in {
                "AXDialog",
                "AXSystemDialog",
            }:
                raise ValueError("editor observation refuses a modal sheet or dialog")
        record = windows[window_index]
        root = elements[0]
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("identity"), str)
            or record.get("identity") != root.get("identity")
            or record.get("title") != root.get("title")
            or (title is not None and record.get("title") != title)
        ):
            raise ValueError(
                "editor observation AX tree root does not match its window record"
            )
    return snapshot


def _snapshot_call(
    pid: int,
    title: str | None,
    *,
    metadata: bool,
    complete: bool,
    expected_live_beta_generation: int,
):
    started = datetime.now(UTC)
    result = ax_snapshot.snapshot(
        pid,
        window_title=title,
        max_elements=2048,
        max_depth=32,
        capture_metadata=metadata,
        expected_live_beta_generation=expected_live_beta_generation,
    )
    finished = datetime.now(UTC)
    return _strict_snapshot(
        result,
        pid=pid,
        title=title,
        started=started,
        finished=finished,
        complete=complete,
    )


def _same_window(left: object, right: object) -> bool:
    return (
        isinstance(left, dict)
        and isinstance(right, dict)
        and all(
            left.get(key) == right.get(key)
            for key in ("index", "identity", "title", "document")
        )
    )


def _window_document(record: dict[str, Any], *, label: str) -> str:
    truncated = record.get("truncated_attributes", [])
    errors = record.get("attribute_errors", {})
    if (
        "document" in truncated
        or (isinstance(errors, dict) and "document" in errors)
        or "document_error" in record
    ):
        raise ValueError(f"{label} AXDocument is truncated or unreadable")
    document = record.get("document")
    if not isinstance(document, str) or not document:
        raise ValueError(f"{label} AXDocument is missing or unreadable")
    return document


def _launch_milliseconds(value: datetime) -> int:
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000


def _generation_milliseconds(generation: int) -> int:
    return (generation + 500) // 1_000


def _launch_matches_generation(launch_date: datetime, generation: int) -> bool:
    # AX launch dates already carry the formatter's millisecond rounding. Keep
    # their serialized millisecond exact while rounding only the precise pin.
    return launch_date.microsecond % 1_000 == 0 and _launch_milliseconds(
        launch_date
    ) == _generation_milliseconds(generation)


def _validated_png(path: Path, receipt: dict[str, Any]) -> bytes:
    """Validate a bounded, non-interlaced RGB/RGBA PNG and its image stream."""
    if not isinstance(receipt, dict):
        raise TypeError("editor PNG capture receipt is malformed")
    if path.is_symlink() or not path.is_file():
        raise ValueError("editor PNG is not a regular file")
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("editor PNG has an invalid size")
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ValueError("editor PNG could not be read") from error
    if len(data) > 64 * 1024 * 1024 or len(data) < 57:
        raise ValueError("editor PNG has an invalid size")
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("editor PNG signature is invalid")
    offset = 8
    chunks: list[tuple[bytes, bytes]] = []
    while offset < len(data):
        if offset + 12 > len(data):
            raise ValueError("editor PNG has a truncated chunk")
        length = int.from_bytes(data[offset : offset + 4], "big")
        end = offset + 12 + length
        if length > 64 * 1024 * 1024 or end > len(data):
            raise ValueError("editor PNG has a truncated or oversized chunk")
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        expected_crc = int.from_bytes(data[offset + 8 + length : end], "big")
        if zlib.crc32(kind + payload) & 0xFFFFFFFF != expected_crc:
            raise ValueError("editor PNG chunk checksum is invalid")
        if len(kind) != 4 or not all(
            65 <= byte <= 90 or 97 <= byte <= 122 for byte in kind
        ):
            raise ValueError("editor PNG chunk name is malformed")
        if (
            kind not in (b"IHDR", b"IDAT", b"IEND", b"sRGB", b"gAMA", b"pHYs")
            and kind[0] & 0x20 == 0
        ):
            raise ValueError("editor PNG has an unsupported critical chunk")
        chunks.append((kind, payload))
        if len(chunks) > 1024:
            raise ValueError("editor PNG has too many chunks")
        offset = end
        if kind == b"IEND":
            if length != 0 or offset != len(data):
                raise ValueError("editor PNG has malformed trailing data")
            break
    kinds = [kind for kind, _ in chunks]
    if not chunks or kinds[0] != b"IHDR" or kinds[-1] != b"IEND":
        raise ValueError("editor PNG is missing required chunks")
    if kinds.count(b"IHDR") != 1 or kinds.count(b"IEND") != 1:
        raise ValueError("editor PNG has duplicate image headers or trailers")
    header = chunks[0][1]
    if len(header) != 13:
        raise ValueError("editor PNG image header is malformed")
    width, height = (
        int.from_bytes(header[:4], "big"),
        int.from_bytes(header[4:8], "big"),
    )
    bit_depth, color_type, compression, filtering, interlace = header[8:]
    if (
        not width
        or not height
        or width * height > 100_000_000
        or bit_depth != 8
        or color_type not in (2, 6)
        or compression != 0
        or filtering != 0
        or interlace != 0
    ):
        raise ValueError("editor PNG image header is unsupported or invalid")
    idat_positions = [index for index, kind in enumerate(kinds) if kind == b"IDAT"]
    if not idat_positions or idat_positions != list(
        range(idat_positions[0], idat_positions[-1] + 1)
    ):
        raise ValueError("editor PNG image data chunks are missing or noncontiguous")
    channels = 3 if color_type == 2 else 4
    row_bytes = width * channels
    expected_decoded = height * (row_bytes + 1)
    if expected_decoded > 400_000_001:
        raise ValueError("editor PNG decoded image exceeds the validation bound")
    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(
            b"".join(payload for kind, payload in chunks if kind == b"IDAT"),
            expected_decoded + 1,
        )
    except zlib.error as error:
        raise ValueError("editor PNG compressed image data is invalid") from error
    if not decoder.eof or decoder.unused_data or len(decoded) != expected_decoded:
        raise ValueError("editor PNG compressed image data is incomplete or oversized")
    if any(decoded[index] > 4 for index in range(0, len(decoded), row_bytes + 1)):
        raise ValueError("editor PNG contains an invalid row filter")
    if (
        not isinstance(receipt.get("png_sha256"), str)
        or receipt.get("png_sha256") != _sha256(data)
        or type(receipt.get("png_bytes")) is not int
        or receipt.get("png_bytes") != len(data)
        or type(receipt.get("pixel_width")) is not int
        or receipt.get("pixel_width") != width
        or type(receipt.get("pixel_height")) is not int
        or receipt.get("pixel_height") != height
    ):
        raise ValueError("editor PNG bytes or dimensions differ from capture receipt")
    return data


def _editor_sample(
    pid: int, set_path: Path, editor_title: str, expected_generation: int
) -> dict[str, Any]:
    # The filtered editor observation verifies exact Beta process identity before
    # any broad AX inventory is requested. Filtered Set/editor records are then
    # compared with the complete inventory to bind independent AXDocument reads.
    editor_ax = _snapshot_call(
        pid,
        editor_title,
        metadata=True,
        complete=False,
        expected_live_beta_generation=expected_generation,
    )
    metadata = _metadata(editor_ax, pid=pid, require_frontmost=False)
    if metadata["generation"] != expected_generation:
        raise ValueError("exact Live process generation differs from expected pin")
    launch_date = _utc_datetime(
        editor_ax["target"].get("launch_date"), field="process launch identity"
    )
    if not _launch_matches_generation(launch_date, expected_generation):
        raise ValueError(
            "Live process launch date differs from expected generation at AX precision"
        )
    set_ax = _snapshot_call(
        pid,
        set_path.stem,
        metadata=False,
        complete=False,
        expected_live_beta_generation=expected_generation,
    )
    app_ax = _snapshot_call(
        pid,
        None,
        metadata=False,
        complete=True,
        expected_live_beta_generation=expected_generation,
    )
    for sample in (set_ax, app_ax):
        if (
            sample["target"].get("pid") != pid
            or sample["target"].get("bundle_identifier") != _BUNDLE_ID
        ):
            raise ValueError("Live process identity changed between AX samples")
        sample_launch = _utc_datetime(
            sample["target"].get("launch_date"), field="process launch identity"
        )
        if sample_launch != launch_date:
            raise ValueError(
                "Live process launch generation changed between AX samples"
            )
    set_url = set_path.as_uri()
    app_windows = app_ax["windows"]
    set_filtered = [
        item
        for item in set_ax["windows"]
        if isinstance(item, dict) and item.get("title") == set_path.stem
    ]
    set_matches = [
        item
        for item in app_windows
        if isinstance(item, dict) and item.get("title") == set_path.stem
    ]
    if len(set_filtered) != 1 or len(set_matches) != 1:
        raise ValueError("exact saved Set title matched zero or multiple windows")
    if (
        not _same_window(set_filtered[0], set_matches[0])
        or _window_document(set_filtered[0], label="filtered saved Set") != set_url
        or _window_document(set_matches[0], label="app-wide saved Set") != set_url
    ):
        raise ValueError("filtered and app-wide saved Set AX identity/document differ")
    editor_filtered = [
        item
        for item in editor_ax["windows"]
        if isinstance(item, dict) and item.get("title") == editor_title
    ]
    editor_matches = [
        item
        for item in app_windows
        if isinstance(item, dict) and item.get("title") == editor_title
    ]
    if len(editor_filtered) != 1 or len(editor_matches) != 1:
        raise ValueError("exact editor title matched zero or multiple AX windows")
    if not _same_window(editor_filtered[0], editor_matches[0]):
        raise ValueError("filtered and app-wide editor AX identity/document differ")
    editor_document = _window_document(editor_filtered[0], label="editor")
    if _window_document(editor_matches[0], label="app-wide editor") != editor_document:
        raise ValueError("filtered and app-wide editor AXDocument differs")
    selected_trees = editor_ax["trees"]
    if len(selected_trees) != 1:
        raise ValueError("exact editor AX tree is missing or ambiguous")
    selected_elements = selected_trees[0].get("elements")
    if not isinstance(selected_elements, list) or not selected_elements:
        raise ValueError("exact editor AX tree is empty")
    return {
        "app_ax": app_ax,
        "editor_ax": editor_ax,
        "set_ax": set_ax,
        "set_window_identity": set_matches[0]["identity"],
        "editor_window_identity": editor_matches[0]["identity"],
        "editor_document": editor_document,
        "metadata": metadata,
        "owner_name": editor_ax["target"].get("process_name"),
        "launch_date": launch_date.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
    }


def _live_build() -> tuple[str, str]:
    path = BETA_APP / "Contents" / "Info.plist"
    try:
        with path.open("rb") as stream:
            info = plistlib.load(stream)
    except (OSError, plistlib.InvalidFileException) as error:
        raise ValueError(
            "exact Live Beta bundle build metadata is unavailable"
        ) from error
    version, build = info.get("CFBundleShortVersionString"), info.get("CFBundleVersion")
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(build, str)
        or not build
    ):
        raise ValueError("exact Live Beta bundle version/build is unavailable")
    return version, build


def capture_editor(
    pid: int,
    set_file: Path,
    editor_title: str,
    output: Path,
    *,
    expected_generation: int,
    expected_set_sha256: str,
    expected_live_version: str,
    expected_live_build: str,
    editor_png: bool = False,
) -> dict[str, Any]:
    if (
        not editor_title
        or editor_title == set_file.stem
        or len(editor_title.encode("utf-8")) > 256
        or "\x00" in editor_title
        or (editor_png and not editor_title.strip())
    ):
        raise ValueError(
            "editor title must be a distinct exact title of at most 256 UTF-8 bytes"
        )
    if type(expected_generation) is not int or expected_generation <= 0:
        raise ValueError("expected process generation must be a positive integer")
    if (
        not isinstance(expected_set_sha256, str)
        or len(expected_set_sha256) != 64
        or any(c not in "0123456789abcdef" for c in expected_set_sha256)
    ):
        raise ValueError("expected Set SHA-256 must be lowercase hexadecimal")
    if not expected_live_version or not expected_live_build:
        raise ValueError("expected Live version and build are required")
    live_version, live_build = _live_build()
    if (live_version, live_build) != (expected_live_version, expected_live_build):
        raise ValueError("exact Live Beta version/build differs from expected pin")
    requested_set = set_file.expanduser()
    if not requested_set.is_absolute():
        raise ValueError("--set must be an absolute path")
    set_path = requested_set.resolve(strict=True)
    if not set_path.is_file() or set_path.suffix.lower() != ".als":
        raise ValueError("--set must name an existing .als file")
    # A symlink alias resolves to a different stem; the AX matcher uses the resolved one.
    if editor_title == set_path.stem:
        raise ValueError(
            "editor title must be a distinct exact title of at most 256 UTF-8 bytes"
        )
    destination = output.expanduser().absolute()
    if (
        destination.exists()
        or destination.is_symlink()
        or not destination.parent.is_dir()
    ):
        raise ValueError("--out must be a new directory under an existing parent")
    set_before = set_path.read_bytes()
    if _sha256(set_before) != expected_set_sha256:
        raise ValueError("saved Set bytes differ from expected pin")
    started = time.monotonic_ns()
    ax_start = datetime.now(UTC)
    before = _editor_sample(pid, set_path, editor_title, expected_generation)
    if before["metadata"]["generation"] != expected_generation:
        raise ValueError("exact Live process generation differs from expected pin")
    if editor_png and (
        not isinstance(before["owner_name"], str)
        or not before["owner_name"].strip()
        or "\x00" in before["owner_name"]
    ):
        raise ValueError("AX process owner name is missing or malformed")
    png_bytes = None
    png_receipt = None
    if editor_png:
        with tempfile.TemporaryDirectory(
            prefix=".live-editor-png-", dir=destination.parent
        ) as temporary_directory:
            temporary_png = Path(temporary_directory) / "editor-window.png"
            png_receipt = capture_window(pid, editor_title, temporary_png)
            if (
                not isinstance(png_receipt, dict)
                or png_receipt.get("output") != str(temporary_png.resolve())
                or png_receipt.get("screen_recording_permission")
                != "preflighted_without_prompt"
            ):
                raise ValueError(
                    "editor PNG capture receipt path or permission status is invalid"
                )
            png_bytes = _validated_png(temporary_png, png_receipt)
    after = _editor_sample(pid, set_path, editor_title, expected_generation)
    set_after = set_path.read_bytes()
    if _sha256(set_after) != expected_set_sha256 or set_after != set_before:
        raise ValueError(
            "saved Set changed or no longer matches expected pin during editor capture"
        )
    for key in (
        "set_window_identity",
        "editor_window_identity",
        "editor_document",
        "launch_date",
        "metadata",
    ):
        if before[key] != after[key]:
            raise ValueError(
                "process or exact Set/editor window identity changed during capture"
            )
    if after["metadata"]["generation"] != expected_generation:
        raise ValueError("exact Live process generation changed during editor capture")
    if editor_png:
        if (
            not isinstance(after["owner_name"], str)
            or not after["owner_name"].strip()
            or "\x00" in after["owner_name"]
            or before["owner_name"] != after["owner_name"]
        ):
            raise ValueError("AX process owner name changed or is malformed")
        target = png_receipt.get("target") if isinstance(png_receipt, dict) else None
        if not isinstance(target, dict):
            raise ValueError("editor PNG capture receipt has no target identity")
        receipt_bounds = target.get("bounds")
        if not isinstance(receipt_bounds, dict):
            raise ValueError("editor PNG capture receipt bounds are malformed")
        receipt_bounds = _valid_bounds(receipt_bounds)
        receipt_pid = target.get("pid")
        receipt_id = target.get("window_id")
        receipt_owner = target.get("owner_name")
        receipt_title = target.get("title")
        if (
            type(receipt_pid) is not int
            or type(receipt_id) is not int
            or receipt_id <= 0
            or not isinstance(receipt_owner, str)
            or not receipt_owner.strip()
            or "\x00" in receipt_owner
            or not isinstance(receipt_title, str)
            or not receipt_title.strip()
            or "\x00" in receipt_title
        ):
            raise ValueError("editor PNG capture receipt target is malformed")
        expected_window = {
            "pid": pid,
            "owner_name": before["owner_name"],
            "window_id": before["metadata"]["window_id"],
            "title": editor_title,
            "bounds": before["metadata"]["bounds"],
        }
        if (
            png_receipt.get("format") != WINDOW_CAPTURE_FORMAT
            or png_receipt.get("status") != "captured"
            or png_receipt.get("read_only") is not True
            or {
                "pid": receipt_pid,
                "owner_name": receipt_owner,
                "window_id": receipt_id,
                "title": receipt_title,
                "bounds": receipt_bounds,
            }
            != expected_window
        ):
            raise ValueError(
                "editor PNG target differs from both exact AX observations"
            )
    if _live_build() != (expected_live_version, expected_live_build):
        raise ValueError("exact Live Beta version/build changed during editor capture")
    if (datetime.now(UTC) - ax_start).total_seconds() > _MAX_OBSERVATION_SECONDS or (
        time.monotonic_ns() - started
    ) > _MAX_OBSERVATION_SECONDS * 1e9:
        raise ValueError("editor observation exceeded its bounded freshness interval")
    destination.mkdir(mode=0o700)
    members: dict[str, dict[str, Any]] = {}
    for name, value in (
        ("app-ax-before.json", before["app_ax"]),
        ("set-ax-before.json", before["set_ax"]),
        ("editor-ax-before.json", before["editor_ax"]),
        ("app-ax-after.json", after["app_ax"]),
        ("set-ax-after.json", after["set_ax"]),
        ("editor-ax-after.json", after["editor_ax"]),
    ):
        members[name] = _write_exclusive(
            destination,
            name,
            (json.dumps(value, indent=2, sort_keys=True) + "\n").encode(),
        )
    if png_bytes is not None:
        members["editor-window.png"] = _write_exclusive(
            destination, "editor-window.png", png_bytes
        )
    manifest = {
        "format": "codex-devtools-live-editor-observation-v1",
        "status": "observed",
        "read_only": True,
        "pid": pid,
        "bundle_path": str(BETA_APP),
        "executable_path": str(BETA_EXEC),
        "process_generation": expected_generation,
        "live_version": live_version,
        "live_build": live_build,
        "set_path": str(set_path),
        "set_sha256": expected_set_sha256,
        "set_ax_window_identity": before["set_window_identity"],
        "editor_title": editor_title,
        "editor_ax_window_identity": before["editor_window_identity"],
        "editor_window_id": before["metadata"]["window_id"],
        "editor_window_bounds_points": before["metadata"]["bounds"],
        "visibility": "visible layer-0 CG window observed",
        "occlusion": "not assessed",
        "track_association": "not observed or inferred",
        "members": members,
        "elapsed_ms": (time.monotonic_ns() - started) / 1e6,
    }
    if editor_png:
        manifest["editor_png"] = "captured between matching AX observations"
        manifest["editor_png_receipt"] = png_receipt
        manifest["editor_png_member"] = members["editor-window.png"]
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    manifest_path = destination / "manifest.json"
    descriptor = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(manifest_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    return manifest
