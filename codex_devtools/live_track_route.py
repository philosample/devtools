"""Read the current MIDI output route for one exact named Live track."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import ax_snapshot, live_transport_control

MAX_SNAPSHOT_AGE_SECONDS = 15.0
_TRACK_MIXER = re.compile(
    r"^(?:SessionView|ArrangementView)\.(?P<track>(?:GroupTrack\[\d+\]\.)*Track\[\d+\])\.Mixer$"
)


def _utc_datetime(value: object, *, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Live route {field} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"Live route {field} is invalid") from error
    if parsed.tzinfo is None:
        raise ValueError(f"Live route {field} has no timezone")
    return parsed.astimezone(UTC)


def _set_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _document_matches(document: object, set_path: Path) -> bool:
    if not isinstance(document, str):
        return False
    try:
        parsed = urlsplit(document)
    except ValueError:
        return False
    if (
        parsed.scheme != "file"
        or parsed.query
        or parsed.fragment
        or parsed.netloc not in ("", "localhost")
    ):
        return False
    observed_path = unquote(parsed.path)
    if observed_path == str(set_path):
        return True
    expected_path = str(set_path)
    alias_pair = (
        expected_path.startswith("/private/tmp/")
        and observed_path == "/tmp/" + expected_path.removeprefix("/private/tmp/")
    ) or (
        observed_path.startswith("/private/tmp/")
        and expected_path == "/tmp/" + observed_path.removeprefix("/private/tmp/")
    )
    if not alias_pair:
        return False
    try:
        observed = Path(observed_path).stat()
        expected = set_path.stat()
    except OSError:
        return False
    return observed.st_dev == expected.st_dev and observed.st_ino == expected.st_ino


def _validate_transport(
    report: object,
    *,
    pid: int,
    bundle_id: str,
    set_url: str,
    window_title: str | None = None,
) -> str:
    if not isinstance(report, dict):
        raise TypeError("exact Live Set inspection returned no receipt")
    target = report.get("target")
    if (
        report.get("status") != "observed"
        or report.get("action") != "inspect"
        or report.get("read_only") is not True
        or report.get("set_url") != set_url
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != bundle_id
        or not isinstance(report.get("set_window_title"), str)
        or not report["set_window_title"]
    ):
        raise ValueError("exact current Live Set or process identity did not verify")
    if window_title is not None and report["set_window_title"] != window_title:
        raise ValueError("Live Set window identity changed during route observation")
    transport = report.get("transport")
    if not isinstance(transport, dict) or any(
        transport.get(key) != 0
        for key in ("play", "link", "arrangement_record", "session_record")
    ):
        raise ValueError("exact Live Set is not verified stopped")
    return report["set_window_title"]


def _validate_snapshot(
    snapshot: object,
    *,
    pid: int,
    bundle_id: str,
    set_path: Path,
    window_title: str,
    now: datetime,
    max_age_seconds: float,
) -> tuple[str, str, dict, list[dict]]:
    if not isinstance(snapshot, dict):
        raise TypeError("Live route AX snapshot is missing")
    target = snapshot.get("target")
    bounds = snapshot.get("bounds")
    if (
        snapshot.get("format") != "codex-devtools-ax-snapshot-v1"
        or snapshot.get("status") != "observed"
        or snapshot.get("read_only") is not True
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != bundle_id
        or not isinstance(bounds, dict)
        or bounds.get("truncated") is not False
        or bounds.get("windows_truncated") is not False
        or bounds.get("window_title_filter") != window_title
    ):
        raise ValueError(
            "Live route AX snapshot is wrong-process, malformed or truncated"
        )
    launch_date = target.get("launch_date")
    _utc_datetime(launch_date, field="process launch identity")
    observed_at = _utc_datetime(
        snapshot.get("observed_at_utc"), field="snapshot timestamp"
    )
    age = (now - observed_at).total_seconds()
    if age < -1.0 or age > max_age_seconds:
        raise ValueError("Live route AX snapshot is stale or from the future")
    windows = snapshot.get("windows")
    trees = snapshot.get("trees")
    if not isinstance(windows, list) or not isinstance(trees, list) or len(trees) != 1:
        raise ValueError("exact Live Set AX window is missing or ambiguous")
    matching_windows = [
        window
        for window in windows
        if isinstance(window, dict) and window.get("title") == window_title
    ]
    if len(matching_windows) != 1:
        raise ValueError("exact Live Set AX window is missing or ambiguous")
    window = matching_windows[0]
    tree = trees[0]
    if (
        not isinstance(window, dict)
        or window.get("title") != window_title
        or not _document_matches(window.get("document"), set_path)
        or window.get("truncated_attributes")
        or window.get("document_error") is not None
        or not isinstance(window.get("identity"), str)
        or not window.get("identity")
        or not isinstance(tree, dict)
        or tree.get("window_index") != window.get("index")
        or not isinstance(tree.get("elements"), list)
    ):
        raise ValueError(
            "Live AX window does not identify the exact current Set document"
        )
    elements = tree["elements"]
    if any(not isinstance(element, dict) for element in elements):
        raise ValueError("Live route AX tree contains a malformed element")
    return launch_date, window["identity"], window, elements


def _route_from_elements(
    elements: list[dict],
    *,
    expected_track_name: str,
) -> dict:
    groups: list[tuple[dict, str]] = []
    for element in elements:
        identifier = element.get("identifier")
        if not isinstance(identifier, str):
            continue
        match = _TRACK_MIXER.fullmatch(identifier)
        if not match:
            continue
        title = element.get("title")
        if not isinstance(title, str) or not title:
            raise ValueError("Live track identity is unavailable in the AX snapshot")
        if title == expected_track_name:
            groups.append((element, match.group("track")))
    if not groups:
        raise ValueError(
            "case-named Live track is missing from the current AX snapshot"
        )
    track_keys = {track_key for _, track_key in groups}
    if len(track_keys) != 1:
        raise ValueError("case-named Live track is ambiguous in the current Set")
    group_ids = [group.get("identifier") for group, _track_key in groups]
    if len(set(group_ids)) != len(group_ids):
        raise ValueError("case-named Live track mixer identity is duplicated")

    routes: list[dict] = []
    for group, _track_key in groups:
        group_index = group.get("index")
        group_id = group.get("identifier")
        direct = [
            element
            for element in elements
            if element.get("parent_index") == group_index
            and element.get("identifier")
            in (f"{group_id}.OutputType", f"{group_id}.OutputChannel")
        ]
        by_identifier: dict[str, list[dict]] = {
            f"{group_id}.OutputType": [],
            f"{group_id}.OutputChannel": [],
        }
        for element in direct:
            by_identifier[element["identifier"]].append(element)
        output_type_rows = by_identifier[f"{group_id}.OutputType"]
        output_channel_rows = by_identifier[f"{group_id}.OutputChannel"]
        if len(output_type_rows) != 1 or len(output_channel_rows) != 1:
            raise ValueError(
                "case-named Live track output route rows are missing or ambiguous"
            )
        output_type_row, output_channel_row = (
            output_type_rows[0],
            output_channel_rows[0],
        )
        if (
            output_type_row.get("role") != "AXPopUpButton"
            or output_channel_row.get("role") != "AXPopUpButton"
            or not isinstance(output_type_row.get("value"), str)
            or not output_type_row["value"]
            or not isinstance(output_channel_row.get("value"), str)
            or not output_channel_row["value"]
        ):
            raise ValueError("case-named Live track output route value is unavailable")
        routes.append(
            {
                "track_key": _track_key,
                "output_type": output_type_row["value"],
                "output_channel": output_channel_row["value"],
                "mixer_identifier": group_id,
            }
        )
    distinct_values = {
        (route["output_type"], route["output_channel"]) for route in routes
    }
    if len(distinct_values) != 1:
        raise ValueError("Live views disagree about the case-named track output route")
    route = routes[0]
    route["views_observed"] = [
        item["mixer_identifier"].split(".", 1)[0] for item in routes
    ]
    return route


def observe_live_track_output_route(
    *,
    pid: int,
    expected_bundle_id: str,
    set_path: Path,
    expected_track_name: str,
    expected_output_type: str,
    expected_output_channel: str,
    max_age_seconds: float = MAX_SNAPSHOT_AGE_SECONDS,
) -> dict:
    """Observe one exact track route from two fresh, same-process Live AX reads."""
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    for value, name in (
        (expected_bundle_id, "bundle identifier"),
        (expected_track_name, "track name"),
        (expected_output_type, "output type"),
        (expected_output_channel, "output channel"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"expected Live {name} is required")
    if (
        type(max_age_seconds) not in (int, float)
        or not 0 < max_age_seconds <= MAX_SNAPSHOT_AGE_SECONDS
    ):
        raise ValueError("route snapshot freshness limit is invalid")

    source_set = live_transport_control._set_file(set_path)
    set_url = source_set.as_uri()
    initial_hash = _set_hash(source_set)
    first_transport = live_transport_control.run_live_transport(
        pid,
        expected_bundle_id=expected_bundle_id,
        set_path=source_set,
        action="inspect",
    )
    window_title = _validate_transport(
        first_transport, pid=pid, bundle_id=expected_bundle_id, set_url=set_url
    )
    first_snapshot = ax_snapshot.snapshot(
        pid, window_title=window_title, max_elements=2048, max_depth=32
    )
    now = datetime.now(UTC)
    first_launch_date, first_window_identity, _, first_elements = _validate_snapshot(
        first_snapshot,
        pid=pid,
        bundle_id=expected_bundle_id,
        set_path=source_set,
        window_title=window_title,
        now=now,
        max_age_seconds=max_age_seconds,
    )
    first_route = _route_from_elements(
        first_elements, expected_track_name=expected_track_name
    )

    second_transport = live_transport_control.run_live_transport(
        pid,
        expected_bundle_id=expected_bundle_id,
        set_path=source_set,
        action="inspect",
    )
    _validate_transport(
        second_transport,
        pid=pid,
        bundle_id=expected_bundle_id,
        set_url=set_url,
        window_title=window_title,
    )
    second_snapshot = ax_snapshot.snapshot(
        pid, window_title=window_title, max_elements=2048, max_depth=32
    )
    completed_at = datetime.now(UTC)
    second_launch_date, second_window_identity, _, second_elements = _validate_snapshot(
        second_snapshot,
        pid=pid,
        bundle_id=expected_bundle_id,
        set_path=source_set,
        window_title=window_title,
        now=completed_at,
        max_age_seconds=max_age_seconds,
    )
    if (
        first_launch_date != second_launch_date
        or first_window_identity != second_window_identity
    ):
        raise ValueError(
            "Live process or exact Set window changed during route observation"
        )
    if (completed_at - now).total_seconds() > max_age_seconds:
        raise ValueError("Live route observation exceeded its freshness limit")
    second_route = _route_from_elements(
        second_elements, expected_track_name=expected_track_name
    )
    if (
        first_route["track_key"] != second_route["track_key"]
        or first_route["output_type"] != second_route["output_type"]
        or first_route["output_channel"] != second_route["output_channel"]
    ):
        raise ValueError("case-named Live track route changed during observation")
    final_hash = _set_hash(source_set)
    if final_hash != initial_hash:
        raise ValueError("exact Set bytes changed during route observation")
    if (
        second_route["output_type"] != expected_output_type
        or second_route["output_channel"] != expected_output_channel
    ):
        raise ValueError(
            "case-named Live track output route does not match the expected route"
        )
    return {
        "status": "observed",
        "read_only": True,
        "observed_at_utc": second_snapshot["observed_at_utc"],
        "target": {
            "pid": pid,
            "bundle_identifier": expected_bundle_id,
            "launch_date": second_launch_date,
        },
        "set_url": set_url,
        "set_sha256": final_hash,
        "set_window_title": window_title,
        "window_identity": second_window_identity,
        "track_name": expected_track_name,
        "track_key": second_route["track_key"],
        "output_type": second_route["output_type"],
        "output_channel": second_route["output_channel"],
        "views_observed": second_route["views_observed"],
        "stable_across_two_snapshots": True,
    }
