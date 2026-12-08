"""READY-bound passive MIDI capture with one exact guarded Live Play."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import stat
import subprocess
import tempfile
import uuid
from itertools import permutations
from pathlib import Path

from . import live_transport_control
from .live_midi_inputs_control import FLAGS as INPUT_FLAGS
from .live_midi_inputs_control import run_live_midi_inputs
from .live_midi_sync_control import run_live_midi_sync
from .live_track_route import observe_live_track_output_route
from .midi_capture import endpoints as midi_endpoints
from .midi_source_capture import MONOTONIC_CLOCK_ID, capture_source

MAX_CALLBACK_SECONDS = live_transport_control.NATIVE_TIMEOUT_SECONDS
MAX_CAPTURE_RECEIPT_METADATA_BYTES = 4 * 1024 * 1024
MAX_CAPTURE_PACKET_RECORD_BYTES = 512
MAX_CAPTURE_RAW_BYTE_JSON_BYTES = 11
MAX_CAPTURE_RECEIPT_BOUND_BYTES = (
    MAX_CAPTURE_RECEIPT_METADATA_BYTES
    + 65_536 * MAX_CAPTURE_PACKET_RECORD_BYTES
    + 1_048_576 * MAX_CAPTURE_RAW_BYTE_JSON_BYTES
)
# Producer limits allow at most 65,536 packets and 1 MiB of raw packet bytes;
# the conservative 47 MiB serialized bound above fits this 64 MiB read ceiling.
MAX_RECEIPT_ARTIFACT_BYTES = 64 * 1024 * 1024
PROFILES = {
    "row5-stock-random": {
        "play_seconds": 16,
        "capture_seconds": 28,
        "tail_seconds": 5,
        "margin_seconds": 3,
        "stop_ack_allowance_seconds": None,
        "require_arrangement_start": False,
    },
    "one-case": {
        "play_seconds": 2,
        "capture_seconds": 24,
        "tail_seconds": 1,
        "margin_seconds": 2,
        "stop_ack_allowance_seconds": 2,
        "require_arrangement_start": True,
    },
    "one-case-preflight": {
        "play_seconds": 2,
        "capture_seconds": 24,
        "tail_seconds": 1,
        "margin_seconds": 2,
        "stop_ack_allowance_seconds": 2,
        "require_arrangement_start": True,
    },
}


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"receipt contains duplicate JSON key: {key}")
        result[key] = value
    return result


def _json_values_match(actual: object, expected: object) -> bool:
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, dict):
        return actual.keys() == expected.keys() and all(
            _json_values_match(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, list):
        return len(actual) == len(expected) and all(
            _json_values_match(actual_value, expected_value)
            for actual_value, expected_value in zip(actual, expected, strict=True)
        )
    return actual == expected


def _matching_json_artifact_sha256(path: Path, expected: dict) -> str | None:
    """Hash a regular receipt only when the same bytes decode to the assessed data."""
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size > MAX_RECEIPT_ARTIFACT_BYTES
        ):
            return None
        chunks = []
        remaining = MAX_RECEIPT_ARTIFACT_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 65_536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        after = os.fstat(descriptor)
        current = path.lstat()
        if (
            len(content) > MAX_RECEIPT_ARTIFACT_BYTES
            or before.st_size != len(content)
            or after.st_size != len(content)
            or (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
            or not stat.S_ISREG(current.st_mode)
            or (current.st_dev, current.st_ino) != (after.st_dev, after.st_ino)
        ):
            return None
        actual = json.loads(content, object_pairs_hook=_reject_duplicate_json_keys)
        if not _json_values_match(actual, expected):
            return None
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
    return hashlib.sha256(content).hexdigest()


def _preflight_capture_play(
    *,
    pid: int,
    expected_bundle_id: str,
    set_path: Path,
    expected_input_count: int,
    expected_output_count: int,
    source_uid: int,
    expected_source_name: str,
    input_route_name: str,
    expected_track_name: str,
    expected_output_type: str,
    expected_output_channel: str,
) -> dict:
    """Read exact host, settings and endpoint state before opening a listener."""
    transport = live_transport_control.run_live_transport(
        pid, expected_bundle_id=expected_bundle_id, set_path=set_path
    )
    if (
        transport.get("status") != "observed"
        or transport.get("action") != "inspect"
        or transport.get("read_only") is not True
        or transport.get("set_url") != set_path.as_uri()
        or not isinstance(transport.get("target"), dict)
        or transport["target"].get("pid") != pid
        or transport["target"].get("bundle_identifier") != expected_bundle_id
        or not isinstance(transport.get("transport"), dict)
        or any(
            transport["transport"].get(key) != 0
            for key in ("play", "link", "arrangement_record", "session_record")
        )
    ):
        raise ValueError("exact Set transport preflight did not verify stopped state")

    sync = run_live_midi_sync(
        pid, expected_bundle_id=expected_bundle_id, expected_count=expected_output_count
    )
    inputs = run_live_midi_inputs(
        pid, expected_bundle_id=expected_bundle_id, expected_count=expected_input_count
    )
    settings = sync.get("settings_window")
    if (
        sync.get("status") != "observed"
        or sync.get("read_only") is not True
        or sync.get("expected_output_count") != expected_output_count
        or not isinstance(sync.get("outputs"), list)
        or len(sync["outputs"]) != expected_output_count
        or any(
            not isinstance(row, dict) or row.get("value") != 0
            for row in sync["outputs"]
        )
        or not isinstance(settings, dict)
        or settings.get("title") != "Settings"
        or not isinstance(settings.get("identity"), str)
    ):
        raise ValueError("complete MIDI Output Sync Settings preflight did not pass")
    input_settings = inputs.get("settings_window")
    checkboxes = inputs.get("checkboxes")
    route_rows = (
        [
            row
            for row in checkboxes
            if isinstance(row, dict)
            and isinstance(row.get("description"), str)
            and row["description"].startswith(f"{input_route_name}: MIDI Input: ")
        ]
        if isinstance(checkboxes, list)
        else []
    )
    route_flags = {
        row["description"].rpartition(": MIDI Input: ")[2]: row for row in route_rows
    }
    if (
        inputs.get("status") != "observed"
        or inputs.get("read_only") is not True
        or inputs.get("expected_input_count") != expected_input_count
        or not isinstance(input_settings, dict)
        or input_settings.get("title") != "Settings"
        or input_settings.get("identity") != settings.get("identity")
        or len(route_rows) != len(INPUT_FLAGS)
        or set(route_flags) != set(INPUT_FLAGS)
        or any(row.get("value") != 0 for row in route_flags.values())
    ):
        raise ValueError("named MIDI input route is missing, ambiguous or enabled")

    endpoint_matches = [
        endpoint
        for endpoint in midi_endpoints()
        if isinstance(endpoint, dict)
        and endpoint.get("direction") == "source"
        and endpoint.get("offline") is False
        and endpoint.get("uniqueID") == source_uid
        and expected_source_name in (endpoint.get("name"), endpoint.get("displayName"))
    ]
    if len(endpoint_matches) != 1:
        raise ValueError(
            "exact online MIDI source name and UID did not resolve uniquely"
        )
    set_sha256 = hashlib.sha256(set_path.read_bytes()).hexdigest()
    route = observe_live_track_output_route(
        pid=pid,
        expected_bundle_id=expected_bundle_id,
        set_path=set_path,
        expected_track_name=expected_track_name,
        expected_output_type=expected_output_type,
        expected_output_channel=expected_output_channel,
    )
    route_target = route.get("target")
    if (
        route.get("status") != "observed"
        or route.get("read_only") is not True
        or route.get("set_url") != transport["set_url"]
        or route.get("set_sha256") != set_sha256
        or not isinstance(route_target, dict)
        or route_target.get("pid") != pid
        or route_target.get("bundle_identifier") != expected_bundle_id
        or route.get("track_name") != expected_track_name
        or route.get("output_type") != expected_output_type
        or route.get("output_channel") != expected_output_channel
    ):
        raise ValueError("case-named Live track route did not bind to this exact Set")
    if transport.get("guarded_action_eligible") is not True:
        raise ValueError(
            "exact Set was observed, but it is outside guarded Play action bounds"
        )
    return {
        "status": "passed",
        "exact_set_transport": {
            "set_url": transport["set_url"],
            "set_sha256": set_sha256,
            "play": transport["transport"]["play"],
        },
        "settings": {
            "window_identity": settings["identity"],
            "input_count": expected_input_count,
            "output_count": expected_output_count,
            "named_input_route": input_route_name,
            "output_sync_all_off": True,
            "named_input_route_all_off": True,
        },
        "source_endpoint": {
            "name": expected_source_name,
            "unique_id": source_uid,
            "offline": False,
        },
        "live_track_output_route": route,
    }


def _preflight_one_case_action_capacity(
    *,
    pid: int,
    expected_bundle_id: str,
    set_path: Path,
) -> None:
    """Refuse known ineligible Sets before the legacy one-case listener opens."""
    transport = live_transport_control.run_live_transport(
        pid, expected_bundle_id=expected_bundle_id, set_path=set_path
    )
    target = transport.get("target")
    state = transport.get("transport")
    if (
        transport.get("status") != "observed"
        or transport.get("action") != "inspect"
        or transport.get("read_only") is not True
        or transport.get("set_url") != set_path.as_uri()
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != expected_bundle_id
        or not isinstance(state, dict)
        or any(
            state.get(key) != 0
            for key in ("play", "link", "arrangement_record", "session_record")
        )
    ):
        raise ValueError("exact Set transport preflight did not verify stopped state")
    if transport.get("guarded_action_eligible") is not True:
        raise ValueError(
            "exact Set was observed, but it is outside guarded Play action bounds"
        )


def assess_one_case_timing(
    ready: dict,
    capture: dict,
    transport: dict,
    *,
    pid: int,
    bundle_id: str,
    set_path: Path,
    source_uid: int,
    require_arrangement_start: bool = True,
    minimum_tail_seconds: int = 1,
) -> dict:
    """Require observed transitions and capture tail in the listener clock domain."""
    marker_ns = ready.get("observed_monotonic_nanoseconds")
    native = capture.get("native")
    capture_start = (
        native.get("startedMonotonicNanoseconds") if isinstance(native, dict) else None
    )
    capture_end = (
        native.get("packetCollectionEndedMonotonicNanoseconds")
        if isinstance(native, dict)
        else None
    )
    play_press = transport.get("play_started_at_monotonic_ns")
    play_on = transport.get("play_on_observed_monotonic_ns")
    stop_press = transport.get("stop_pressed_at_monotonic_ns")
    stop_off = transport.get("stop_off_observed_monotonic_ns")
    latest = transport.get("latest_play_start_monotonic_nanoseconds")
    packets = native.get("packets") if isinstance(native, dict) else None
    values = (
        marker_ns,
        capture_start,
        capture_end,
        play_press,
        play_on,
        stop_press,
        stop_off,
        latest,
    )
    if any(type(value) is not int or value <= 0 for value in values):
        return {
            "status": "incomplete",
            "reason": "actual READY, Play, Stop, or capture boundary timestamp is missing",
        }
    ordered = (
        capture_start
        <= marker_ns
        <= play_press
        <= play_on
        <= stop_press
        <= stop_off
        <= capture_end
    )
    latest_allowed = play_press <= latest
    tail_ns = capture_end - stop_off
    minimum_tail_ns = minimum_tail_seconds * 1_000_000_000
    tail_met = tail_ns >= minimum_tail_ns
    observed_packets = packets if isinstance(packets, list) else []
    source_matches = all(
        isinstance(packet, dict) and packet.get("sourceUniqueID") == source_uid
        for packet in observed_packets
    )
    packet_timestamps_valid = all(
        isinstance(packet, dict)
        and type(packet.get("observedMonotonicNanoseconds")) is int
        and capture_start <= packet["observedMonotonicNanoseconds"] <= capture_end
        for packet in observed_packets
    )
    play_packets = [
        packet
        for packet in observed_packets
        if isinstance(packet, dict)
        and type(packet.get("observedMonotonicNanoseconds")) is int
        and play_press <= packet["observedMonotonicNanoseconds"] < stop_press
    ]
    note_debt: dict[tuple[int, int], int] = {}
    play_note_debt: dict[tuple[int, int], int] = {}
    note_ons = 0
    note_offs = 0
    play_note_ons = 0
    play_note_releases = 0
    raw_note_events = []
    parsed_note_events = []
    packet_messages_assessable = True
    packet_message_errors = []
    note_event_order_assessable = True
    note_event_order_errors = []
    note_packet_core_timestamps = {}
    for packet_index, packet in enumerate(observed_packets):
        raw = packet.get("bytes") if isinstance(packet, dict) else None
        if (
            not isinstance(raw, list)
            or not raw
            or any(type(value) is not int or not 0 <= value <= 255 for value in raw)
        ):
            packet_messages_assessable = False
            packet_message_errors.append(
                {
                    "sequence": packet.get("sequence")
                    if isinstance(packet, dict)
                    else None,
                    "reason": "raw packet bytes are missing or invalid",
                }
            )
            continue
        timestamp = packet.get("observedMonotonicNanoseconds")
        core_timestamp = packet.get("coreMIDITimestamp")
        sequence = packet.get("sequence")
        byte_offset = 0
        packet_has_note_events = False
        while byte_offset < len(raw):
            status_byte = raw[byte_offset]
            if not 0x80 <= status_byte <= 0xEF:
                packet_messages_assessable = False
                packet_message_errors.append(
                    {
                        "sequence": sequence,
                        "byte_offset": byte_offset,
                        "reason": "system, running-status, or data byte is unsupported",
                    }
                )
                break
            message_length = 2 if status_byte & 0xF0 in (0xC0, 0xD0) else 3
            message_end = byte_offset + message_length
            if message_end > len(raw):
                packet_messages_assessable = False
                packet_message_errors.append(
                    {
                        "sequence": sequence,
                        "byte_offset": byte_offset,
                        "reason": "truncated channel-voice message",
                    }
                )
                break
            data = raw[byte_offset + 1 : message_end]
            if any(value > 0x7F for value in data):
                packet_messages_assessable = False
                packet_message_errors.append(
                    {
                        "sequence": sequence,
                        "byte_offset": byte_offset,
                        "reason": "channel-voice data byte is outside the 7-bit range",
                    }
                )
                break
            status = status_byte & 0xF0
            if status in (0x80, 0x90):
                packet_has_note_events = True
                pitch, velocity = data
                identity = (status_byte & 0x0F, pitch)
                is_on = status == 0x90 and velocity != 0
                parsed_note_events.append(
                    (
                        packet_index,
                        byte_offset,
                        identity,
                        is_on,
                        timestamp,
                        core_timestamp,
                        sequence,
                        packet.get("sourceUniqueID"),
                    )
                )
            byte_offset = message_end
        if packet_has_note_events:
            # Compare only CoreMIDI host ticks here. Do not compare them with
            # the separately sampled monotonic-nanosecond callback times.
            # Zero means "now", not an ordered numeric event timestamp.
            if type(core_timestamp) is not int or core_timestamp <= 0:
                note_event_order_assessable = False
                note_event_order_errors.append(
                    {
                        "sequence": sequence,
                        "core_midi_timestamp": core_timestamp,
                        "reason": "note packet has zero or unavailable CoreMIDI event time",
                    }
                )
            else:
                note_packet_core_timestamps[packet_index] = core_timestamp

    note_packets = sorted(note_packet_core_timestamps.items())
    timestamp_groups = []
    previous_note_packet_core_timestamp = None
    for packet_index, core_timestamp in note_packets:
        if (
            previous_note_packet_core_timestamp is not None
            and core_timestamp < previous_note_packet_core_timestamp
        ):
            note_event_order_assessable = False
            note_event_order_errors.append(
                {
                    "sequence": observed_packets[packet_index].get("sequence"),
                    "core_midi_timestamp": core_timestamp,
                    "previous_core_midi_timestamp": previous_note_packet_core_timestamp,
                    "reason": "note packet CoreMIDI event time moves backward in packet sequence",
                }
            )
        if timestamp_groups and core_timestamp == previous_note_packet_core_timestamp:
            timestamp_groups[-1].append(packet_index)
        else:
            timestamp_groups.append([packet_index])
        previous_note_packet_core_timestamp = core_timestamp

    events_by_packet = {}
    for event in parsed_note_events:
        events_by_packet.setdefault(event[0], []).append(event)
    if note_event_order_assessable:
        order_invariant, order_error = _all_packet_orders_have_same_debt_result(
            events_by_packet,
            timestamp_groups,
            play_press=play_press,
            stop_press=stop_press,
            capture_end=capture_end,
        )
        if not order_invariant:
            note_event_order_assessable = False
            note_event_order_errors.append({"reason": order_error})

    for (
        _,
        byte_offset,
        identity,
        is_on,
        timestamp,
        core_timestamp,
        sequence,
        event_source_uid,
    ) in parsed_note_events:
        if is_on:
            note_debt[identity] = note_debt.get(identity, 0) + 1
            note_ons += 1
            kind = "note_on"
            if type(timestamp) is int and play_press <= timestamp < stop_press:
                play_note_debt[identity] = play_note_debt.get(identity, 0) + 1
                play_note_ons += 1
        else:
            note_debt[identity] = max(0, note_debt.get(identity, 0) - 1)
            note_offs += 1
            kind = "note_off"
            if type(timestamp) is int and timestamp <= capture_end:
                pending_play_notes = play_note_debt.get(identity, 0)
                if pending_play_notes:
                    play_note_debt[identity] = pending_play_notes - 1
                    play_note_releases += 1
        raw_note_events.append(
            {
                "sequence": sequence,
                "byte_offset": byte_offset,
                "source_unique_id": event_source_uid,
                "observed_monotonic_nanoseconds": timestamp,
                "core_midi_timestamp": core_timestamp,
                "channel": identity[0] + 1,
                "pitch": identity[1],
                "kind": kind,
            }
        )
    raw_releases = (
        packet_messages_assessable
        and note_event_order_assessable
        and note_ons > 0
        and note_offs > 0
        and not any(note_debt.values())
    )
    play_note_release = (
        packet_messages_assessable
        and note_event_order_assessable
        and play_note_ons > 0
        and play_note_releases > 0
        and not any(play_note_debt.values())
    )
    same_clock = (
        ready.get("clock_id") == MONOTONIC_CLOCK_ID
        and isinstance(native, dict)
        and native.get("clock_id") == MONOTONIC_CLOCK_ID
        and transport.get("clock_id") == MONOTONIC_CLOCK_ID
    )
    target = transport.get("target")
    transport_state = transport.get("transport")
    before_stop = transport.get("transport_before_stop")
    actions = transport.get("actions")
    semantic = (
        transport.get("status") == "complete"
        and isinstance(target, dict)
        and target.get("pid") == pid
        and target.get("bundle_identifier") == bundle_id
        and transport.get("set_url") == set_path.as_uri()
        and isinstance(transport_state, dict)
        and all(
            transport_state.get(key) == 0
            for key in ("play", "link", "arrangement_record", "session_record")
        )
        and isinstance(before_stop, dict)
        and before_stop.get("play") == 1
        and all(
            before_stop.get(key) == 0
            for key in ("link", "arrangement_record", "session_record")
        )
        and transport.get("play_readback") == "verified"
        and transport.get("stop_play_readback") == "verified"
        and isinstance(actions, dict)
        and actions.get("play", {}).get("outcome") == "known"
        and actions.get("stop", {}).get("outcome") == "known"
    )
    position = transport.get("arrangement_start")
    position_observed_at = (
        position.get("observed_at_monotonic_ns") if isinstance(position, dict) else None
    )
    position_matches = (
        isinstance(position, dict)
        and all(position.get(key) == 1 for key in ("bars", "beats", "subdivisions"))
        and type(position_observed_at) is int
        and 0 < position_observed_at <= play_press
    )
    arrangement_start_matches = position_matches if require_arrangement_start else None
    return {
        "status": "passed"
        if ordered
        and latest_allowed
        and tail_met
        and source_matches
        and packet_timestamps_valid
        and bool(play_packets)
        and raw_releases
        and play_note_release
        and same_clock
        and semantic
        and (position_matches or not require_arrangement_start)
        else "failed",
        "same_monotonic_clock": same_clock,
        "clock_id": MONOTONIC_CLOCK_ID,
        "capture_started_monotonic_ns": capture_start,
        "ready_monotonic_ns": marker_ns,
        "play_pressed_monotonic_ns": play_press,
        "play_on_observed_monotonic_ns": play_on,
        "stop_pressed_monotonic_ns": stop_press,
        "stop_off_observed_monotonic_ns": stop_off,
        "packet_collection_ended_monotonic_ns": capture_end,
        "latest_play_start_monotonic_ns": latest,
        "play_after_ready_ns": play_press - marker_ns,
        "capture_end_after_stop_ns": tail_ns,
        "observed_tail_minimum_ns": minimum_tail_ns,
        "ordered_capture_play_stop": ordered,
        "latest_start_respected": latest_allowed,
        "tail_minimum_met": tail_met,
        "source_uid_matches": source_matches,
        "packet_timestamps_in_capture_window": packet_timestamps_valid,
        "packet_count": len(observed_packets),
        "packet_messages_assessable": packet_messages_assessable,
        "packet_message_errors": packet_message_errors,
        "note_event_order_assessable": note_event_order_assessable,
        "note_event_order_errors": note_event_order_errors,
        "packets_during_play": len(play_packets),
        "ready_observed": True,
        "play_overlap": {
            "status": "observed" if play_note_ons else "missing",
            "packet_count": len(play_packets),
            "positive_note_on_count": play_note_ons,
        },
        "play_note_release": {
            "positive_note_on_count": play_note_ons,
            "matched_release_count": (
                play_note_releases if note_event_order_assessable else None
            ),
            "all_play_note_debt_released": note_event_order_assessable
            and not any(play_note_debt.values()),
            "passed": play_note_release,
        },
        "raw_releases": {
            "note_on_count": note_ons,
            "note_off_count": note_offs,
            "zero_note_debt": note_event_order_assessable
            and not any(note_debt.values()),
            "passed": raw_releases,
            "event_order_basis": (
                "packet sequence with byte offset within packet; equal CoreMIDI ticks "
                "are admitted only when all packet orders have identical raw and Play "
                "debt and matched-release outcomes"
            ),
            "events": raw_note_events,
        },
        "tail": {
            "stop_off_observed_monotonic_ns": stop_off,
            "capture_end_monotonic_ns": capture_end,
            "duration_ns": tail_ns,
            "minimum_ns": minimum_tail_ns,
            "passed": tail_met,
        },
        "transport_semantics_match": semantic,
        "arrangement_start_required": require_arrangement_start,
        "arrangement_start_matches": arrangement_start_matches,
        "arrangement_position_observed_monotonic_ns": position_observed_at,
    }


def _all_packet_orders_have_same_debt_result(
    events_by_packet: dict[int, list[tuple]],
    timestamp_groups: list[list[int]],
    *,
    play_press: int,
    stop_press: int,
    capture_end: int,
) -> tuple[bool, str]:
    """Exhaust equal-tick packet orders and require one final debt result."""
    max_ambiguous_evaluations = 4096
    max_states = 4096
    max_state_transitions = 1_000_000
    # The ambiguity budget is global to this full assessment. Deterministic
    # singleton/disjoint groups are applied once per reachable state instead.

    def freeze(debt: dict[tuple[int, int], int]) -> tuple:
        return tuple(sorted((key, value) for key, value in debt.items() if value))

    states = {((), (), 0)}
    ambiguous_evaluations = 0
    state_transitions = 0
    for packet_group in timestamp_groups:
        seen_identities = set()
        pairwise_disjoint = True
        for packet_index in packet_group:
            packet_identities = {event[2] for event in events_by_packet[packet_index]}
            if seen_identities.intersection(packet_identities):
                pairwise_disjoint = False
                break
            seen_identities.update(packet_identities)
        ambiguous_group = len(packet_group) > 1 and not pairwise_disjoint
        next_states = set()
        for raw_state, play_state, release_count in states:
            for packet_order in (
                permutations(packet_group)
                if ambiguous_group
                else (tuple(packet_group),)
            ):
                if ambiguous_group:
                    ambiguous_evaluations += 1
                state_transitions += 1
                if ambiguous_evaluations > max_ambiguous_evaluations:
                    return (
                        False,
                        "overlapping-key equal-timestamp exploration exceeds the global order bound",
                    )
                if state_transitions > max_state_transitions:
                    return (
                        False,
                        "reachable debt-state propagation exceeds the global work bound",
                    )
                raw_debt = dict(raw_state)
                play_debt = dict(play_state)
                matched_play_releases = release_count
                for packet_index in packet_order:
                    for event in events_by_packet[packet_index]:
                        _, _, identity, is_on, observed_ns, *_ = event
                        if is_on:
                            raw_debt[identity] = raw_debt.get(identity, 0) + 1
                            if (
                                type(observed_ns) is int
                                and play_press <= observed_ns < stop_press
                            ):
                                play_debt[identity] = play_debt.get(identity, 0) + 1
                        else:
                            raw_debt[identity] = max(0, raw_debt.get(identity, 0) - 1)
                            if type(observed_ns) is int and observed_ns <= capture_end:
                                pending = play_debt.get(identity, 0)
                                if pending:
                                    play_debt[identity] = pending - 1
                                    matched_play_releases += 1
                next_states.add(
                    (freeze(raw_debt), freeze(play_debt), matched_play_releases)
                )
                if len(next_states) > max_states:
                    return (
                        False,
                        "equal-timestamp debt state space exceeds the exhaustive bound",
                    )
        states = next_states
    if len(states) != 1:
        return (
            False,
            "cross-packet order changes final raw debt or in-Play release result",
        )
    return (
        True,
        "all permitted packet orders yield the same final debt and release result",
    )


def _capture_profile(
    profile_name: str,
    *,
    pid: int,
    expected_bundle_id: str,
    set_path: Path,
    source_uid: int,
    expected_output_count: int,
    capture_out: Path,
    transport_receipt: Path,
    expected_source_name: str | None = None,
    expected_input_count: int | None = None,
    input_route_name: str | None = None,
    expected_track_name: str | None = None,
    expected_output_type: str | None = None,
    expected_output_channel: str | None = None,
    max_events: int = 256,
    max_bytes: int = 4096,
) -> dict:
    attempt_id = str(uuid.uuid4())
    if profile_name not in PROFILES:
        raise ValueError(
            "capture-play profile must be one of the fixed approved profiles"
        )
    profile = PROFILES[profile_name]
    play_seconds = profile["play_seconds"]
    capture_seconds = profile["capture_seconds"]
    tail_seconds = profile["tail_seconds"]
    margin_seconds = profile["margin_seconds"]
    stop_ack_allowance_seconds = profile["stop_ack_allowance_seconds"]
    latest_start_after_ready = (
        capture_seconds
        - play_seconds
        - (stop_ack_allowance_seconds or 0)
        - tail_seconds
        - margin_seconds
    )
    capture_out = capture_out.expanduser().absolute()
    transport_receipt = transport_receipt.expanduser().absolute()
    if capture_out == transport_receipt:
        raise ValueError("capture and transport receipts must be separate files")
    if capture_out.exists() or capture_out.is_symlink():
        raise ValueError(f"capture output already exists: {capture_out}")
    if transport_receipt.exists() or transport_receipt.is_symlink():
        raise ValueError(f"transport receipt already exists: {transport_receipt}")
    if platform.system() != "Darwin":
        raise ValueError("guarded capture-play requires macOS")
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    if not isinstance(expected_bundle_id, str) or not expected_bundle_id.strip():
        raise ValueError("expected bundle identifier is required")
    set_path = live_transport_control._set_file(set_path)
    if type(source_uid) is not int or not -(2**31) <= source_uid < 2**31:
        raise ValueError("source UID must be a signed 32-bit integer")
    if type(expected_output_count) is not int or not 1 <= expected_output_count <= 128:
        raise ValueError("expected output count must be between 1 and 128")
    preflight = None
    requires_preflight = profile_name in {"row5-stock-random", "one-case-preflight"}
    if requires_preflight:
        if (
            type(expected_input_count) is not int
            or not 1 <= expected_input_count <= 128
        ):
            preflight_error = "preflight profile requires expected MIDI input row count"
        elif any(
            not isinstance(value, str) or not value.strip()
            for value in (
                expected_source_name,
                input_route_name,
                expected_track_name,
                expected_output_type,
                expected_output_channel,
            )
        ):
            preflight_error = "preflight profile requires exact source, input route, track and output route names"
        else:
            preflight_error = None
        if preflight_error is not None:
            return {
                "format": (
                    "codex-devtools-row5-capture-play-v1"
                    if profile_name == "row5-stock-random"
                    else "codex-devtools-capture-play-v1"
                ),
                "status": "refused",
                "attempt_id": attempt_id,
                "phase": "pre-listener-preflight",
                "profile": {"name": profile_name, **profile},
                "error": preflight_error,
                "capture": None,
                "transport_outcome": {"status": "not_attempted"},
                "preflight": {"status": "failed"},
            }
        try:
            preflight = _preflight_capture_play(
                pid=pid,
                expected_bundle_id=expected_bundle_id,
                set_path=set_path,
                expected_input_count=expected_input_count,
                expected_output_count=expected_output_count,
                source_uid=source_uid,
                expected_source_name=expected_source_name,
                input_route_name=input_route_name,
                expected_track_name=expected_track_name,
                expected_output_type=expected_output_type,
                expected_output_channel=expected_output_channel,
            )
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
            return {
                "format": (
                    "codex-devtools-row5-capture-play-v1"
                    if profile_name == "row5-stock-random"
                    else "codex-devtools-capture-play-v1"
                ),
                "status": "refused",
                "attempt_id": attempt_id,
                "phase": "pre-listener-preflight",
                "profile": {"name": profile_name, **profile},
                "error": str(error),
                "capture": None,
                "transport_outcome": {"status": "not_attempted"},
                "preflight": {"status": "failed"},
            }

    if profile_name == "one-case":
        try:
            _preflight_one_case_action_capacity(
                pid=pid,
                expected_bundle_id=expected_bundle_id,
                set_path=set_path,
            )
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
            return {
                "format": "codex-devtools-capture-play-v1",
                "status": "refused",
                "attempt_id": attempt_id,
                "phase": "pre-listener-preflight",
                "profile": {"name": profile_name, **profile},
                "error": str(error),
                "capture": None,
                "transport_outcome": {"status": "not_attempted"},
            }

    source = Path(live_transport_control.__file__).with_name("live_transport.swift")
    outcome: dict = {
        "status": "not_attempted",
        "reason": "validated READY has not arrived",
    }
    with tempfile.TemporaryDirectory(prefix="codex-capture-play-") as temporary:
        helper = Path(temporary) / "live_transport"
        try:
            compilation = live_transport_control._compile_helper(source, helper)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            if profile_name in {"one-case", "one-case-preflight"}:
                return {
                    "format": "codex-devtools-capture-play-v1",
                    "status": "failed",
                    "attempt_id": attempt_id,
                    "profile": {
                        "name": profile_name,
                        **profile,
                        "latest_start_after_ready_seconds": latest_start_after_ready,
                        "stop_ack_allowance_seconds": stop_ack_allowance_seconds,
                    },
                    "ready": None,
                    "capture_run_id_matches": False,
                    "capture": None,
                    "transport_outcome": {
                        "status": "failed",
                        "phase": "helper-compile",
                        "error": str(error),
                    },
                    "timing": {
                        "status": "incomplete",
                        "reason": "transport helper did not compile",
                    },
                    "artifacts": {},
                }
            return {
                "status": "failed",
                "phase": "helper-compile",
                "error": str(error),
                "capture": None,
                "transport": None,
            }
        if compilation.returncode != 0:
            if profile_name in {"one-case", "one-case-preflight"}:
                return {
                    "format": "codex-devtools-capture-play-v1",
                    "status": "failed",
                    "attempt_id": attempt_id,
                    "profile": {
                        "name": profile_name,
                        **profile,
                        "latest_start_after_ready_seconds": latest_start_after_ready,
                        "stop_ack_allowance_seconds": stop_ack_allowance_seconds,
                    },
                    "ready": None,
                    "capture_run_id_matches": False,
                    "capture": None,
                    "transport_outcome": {
                        "status": "failed",
                        "phase": "helper-compile",
                        "error": compilation.stderr.strip()[-2000:]
                        or "native transport helper compilation failed",
                    },
                    "timing": {
                        "status": "incomplete",
                        "reason": "transport helper did not compile",
                    },
                    "artifacts": {},
                }
            return {
                "status": "failed",
                "phase": "helper-compile",
                "error": compilation.stderr.strip()[-2000:]
                or "native transport helper compilation failed",
                "capture": None,
                "transport": None,
            }

        if requires_preflight:
            try:
                preflight = _preflight_capture_play(
                    pid=pid,
                    expected_bundle_id=expected_bundle_id,
                    set_path=set_path,
                    expected_input_count=expected_input_count,
                    expected_output_count=expected_output_count,
                    source_uid=source_uid,
                    expected_source_name=expected_source_name,
                    input_route_name=input_route_name,
                    expected_track_name=expected_track_name,
                    expected_output_type=expected_output_type,
                    expected_output_channel=expected_output_channel,
                )
            except (
                OSError,
                TypeError,
                ValueError,
                subprocess.SubprocessError,
            ) as error:
                return {
                    "format": (
                        "codex-devtools-row5-capture-play-v1"
                        if profile_name == "row5-stock-random"
                        else "codex-devtools-capture-play-v1"
                    ),
                    "status": "refused",
                    "attempt_id": attempt_id,
                    "phase": "pre-listener-preflight",
                    "profile": {"name": profile_name, **profile},
                    "error": str(error),
                    "capture": None,
                    "transport_outcome": {"status": "not_attempted"},
                    "preflight": {"status": "failed"},
                }

        def play_from_ready(marker: dict) -> None:
            nonlocal outcome
            try:
                report = live_transport_control.run_live_transport(
                    pid,
                    expected_bundle_id=expected_bundle_id,
                    set_path=set_path,
                    action="play",
                    play_for_seconds=play_seconds,
                    expected_count=expected_output_count,
                    receipt_path=transport_receipt,
                    execute=True,
                    _prepared_helper=helper,
                    _ready_monotonic_ns=marker["observed_monotonic_nanoseconds"],
                    _capture_seconds=capture_seconds,
                    _tail_seconds=tail_seconds,
                    _margin_seconds=margin_seconds,
                    _require_arrangement_start=profile["require_arrangement_start"],
                    _stop_ack_allowance_seconds=stop_ack_allowance_seconds,
                    _attempt_id=attempt_id,
                )
                outcome = {
                    "status": report.get("status", "failed"),
                    "attempt_id": attempt_id,
                    "run_id": marker["run_id"],
                    "ready": marker,
                    "ready_monotonic_nanoseconds": marker[
                        "observed_monotonic_nanoseconds"
                    ],
                    "transport_receipt": str(transport_receipt),
                    "transport": report,
                }
            except (
                KeyError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                subprocess.SubprocessError,
            ) as error:
                outcome = {
                    "status": "failed",
                    "phase": "ready-bound-play",
                    "error": str(error),
                    "transport_receipt": str(transport_receipt),
                }

        capture = capture_source(
            capture_out,
            source_uid,
            seconds=capture_seconds,
            max_events=max_events,
            max_bytes=max_bytes,
            on_ready=play_from_ready,
            callback_wait_seconds=MAX_CALLBACK_SECONDS,
        )
    status = (
        "captured_and_played"
        if capture.get("status") == "captured" and outcome.get("status") == "complete"
        else "failed"
    )
    if profile_name in {"one-case", "one-case-preflight", "row5-stock-random"}:
        ready = capture.get("ready")
        native = capture.get("native")
        capture_id_matches = (
            isinstance(ready, dict)
            and ready == outcome.get("ready")
            and ready.get("source_uid") == source_uid
            and ready.get("run_id") == capture.get("run_id") == outcome.get("run_id")
        )
        if profile_name == "row5-stock-random":
            capture_id_matches = (
                capture_id_matches
                and isinstance(native, dict)
                and native.get("runID") == capture.get("run_id")
                and native.get("processID") == ready.get("process_id")
                and native.get("requestedSourceUID") == source_uid
                and isinstance(native.get("source"), dict)
                and native["source"].get("uniqueID") == source_uid
                and native["source"].get("offline") is False
            )
        require_arrangement_start = profile_name != "row5-stock-random"
        timing = assess_one_case_timing(
            ready or {},
            capture,
            outcome.get("transport", {}),
            pid=pid,
            bundle_id=expected_bundle_id,
            set_path=set_path,
            source_uid=source_uid,
            require_arrangement_start=require_arrangement_start,
            minimum_tail_seconds=tail_seconds,
        )
        report = outcome.get("transport", {})
        attempt_id_matches = (
            profile_name != "row5-stock-random"
            or isinstance(report, dict)
            and report.get("attempt_id") == attempt_id == outcome.get("attempt_id")
        )
        artifacts = {}
        expected_artifacts = {"capture": capture, "transport": report}
        for artifact_name, artifact_path in (
            ("capture", capture_out),
            ("transport", transport_receipt),
        ):
            if profile_name == "row5-stock-random":
                digest = _matching_json_artifact_sha256(
                    artifact_path, expected_artifacts[artifact_name]
                )
                if digest is not None:
                    artifacts[artifact_name] = {
                        "path": str(artifact_path),
                        "sha256": digest,
                    }
            elif artifact_path.is_file() and not artifact_path.is_symlink():
                artifacts[artifact_name] = {
                    "path": str(artifact_path),
                    "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
                }
        artifacts_complete = set(artifacts) == {"capture", "transport"}
        if (
            not capture_id_matches
            or not attempt_id_matches
            or timing.get("status") != "passed"
            or not artifacts_complete
        ):
            status = "failed"
        if profile_name == "row5-stock-random":
            result = {
                "format": "codex-devtools-row5-capture-play-v1",
                "status": status,
                "attempt_id": attempt_id,
                "profile": {
                    "play_seconds": play_seconds,
                    "capture_seconds": capture_seconds,
                    "tail_seconds": tail_seconds,
                    "safety_margin_seconds": margin_seconds,
                    "latest_start_after_ready_seconds": 4,
                },
                "ready": ready,
                "capture_run_id_matches": capture_id_matches,
                "attempt_id_matches": attempt_id_matches,
                "capture": capture,
                "transport_outcome": outcome,
                "timing": timing,
                "artifacts": artifacts,
            }
            if preflight is not None:
                result["preflight"] = preflight
            return result
        result = {
            "format": "codex-devtools-capture-play-v1",
            "status": status,
            "attempt_id": attempt_id,
            "profile": {
                "name": profile_name,
                **profile,
                "latest_start_after_ready_seconds": latest_start_after_ready,
                "stop_ack_allowance_seconds": stop_ack_allowance_seconds,
            },
            "ready": ready,
            "capture_run_id_matches": capture_id_matches,
            "capture": capture,
            "transport_outcome": outcome,
            "timing": timing,
            "artifacts": artifacts,
        }
        if preflight is not None:
            result["preflight"] = preflight
        return result
    result = {
        "format": "codex-devtools-row5-capture-play-v1",
        "status": status,
        "attempt_id": attempt_id,
        "profile": {
            "play_seconds": play_seconds,
            "capture_seconds": capture_seconds,
            "tail_seconds": tail_seconds,
            "safety_margin_seconds": margin_seconds,
            "latest_start_after_ready_seconds": 4,
        },
        "capture": capture,
        "transport_outcome": outcome,
    }
    if preflight is not None:
        result["preflight"] = preflight
    return result


def capture_stock_random(**kwargs: object) -> dict:
    """Compatibility entry point for the frozen Row 5 profile."""
    return _capture_profile("row5-stock-random", **kwargs)


def capture_one_case(**kwargs: object) -> dict:
    """Run the fixed short guarded capture profile."""
    return _capture_profile("one-case", **kwargs)


def capture_one_case_preflight(**kwargs: object) -> dict:
    """Opt in to pre-listener Set, MIDI Settings and route observation gates."""
    return _capture_profile("one-case-preflight", **kwargs)
