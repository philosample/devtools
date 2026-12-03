"""Opt-in paired, historical Live MIDI Track/Output Sync restoration."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import stat
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import live_midi_inputs_control as inputs
from . import live_midi_sync_control as sync

FORMAT = "codex-devtools-live-midi-combined-restore-v1"
RECEIPT_FORMAT = "codex-devtools-live-midi-combined-restore-receipt-v1"
INPUT_TRACK_SUFFIX = ": MIDI Input: Track"
OUTPUT_SYNC_SUFFIX = ": MIDI Output: Sync"
MAX_SECONDS = 180


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inventory_sha256(value: dict) -> str:
    payload = {key: item for key, item in value.items() if key != "inventory_sha256"}
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())


def _read_json(path: Path, label: str) -> tuple[dict, bytes]:
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 1_000_000
    ):
        raise ValueError(f"{label} must be an absolute regular file, never a symlink")
    raw = path.read_bytes()
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError(f"{label} is not valid JSON") from error
    if not isinstance(value, dict):
        raise ValueError(f"{label} must contain a JSON object")  # noqa: TRY004 -- malformed JSON follows the CLI ValueError contract
    return value, raw


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _describe_rows(value: dict) -> dict[str, dict]:
    rows = value.get("checkboxes")
    if not isinstance(rows, list) or not rows:
        raise ValueError("complete checkbox inventory is missing")
    result = {}
    identities = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("checkbox inventory contains an invalid row")  # noqa: TRY004 -- malformed JSON follows the CLI ValueError contract
        identity = row.get("identity")
        description = row.get("description")
        if (
            not isinstance(identity, str)
            or not identity
            or identity in identities
            or not isinstance(description, str)
            or not description
            or description in result
            or row.get("role") != "AXCheckBox"
            or type(row.get("enabled")) is not bool
            or type(row.get("value")) is not int
            or row["value"] not in (0, 1)
        ):
            raise ValueError(
                "checkbox description, role, enabled state or identity is ambiguous"
            )
        identities.add(identity)
        result[description] = row
    return result


def _same_bounds(original: object, current: object) -> bool:
    if not isinstance(original, dict) or not isinstance(current, dict):
        return False
    return original == current


def _input_family_bounds(value: dict) -> dict:
    bounds = value.get("bounds")
    fields = (
        "max_elements",
        "max_depth",
        "max_windows",
        "elements_observed",
        "windows_observed",
        "truncated",
    )
    if not isinstance(bounds, dict) or any(field not in bounds for field in fields):
        raise ValueError("complete input Settings bounds are missing")
    return {field: bounds[field] for field in fields}


def _settings_identity(value: dict) -> str:
    window = value.get("settings_window")
    if (
        not isinstance(window, dict)
        or window.get("title") != "Settings"
        or not isinstance(window.get("identity"), str)
        or not window["identity"]
    ):
        raise ValueError("unique Settings window identity is missing")
    return window["identity"]


def _sync_settings_window(value: dict) -> dict:
    window = value.get("settings_window")
    bounds = value.get("bounds")
    if (
        not isinstance(window, dict)
        or not isinstance(bounds, dict)
        or type(window.get("index")) is not int
        or type(bounds.get("window_count")) is not int
        or not 0 <= window["index"] < bounds["window_count"]
    ):
        raise ValueError(
            "Settings window index is outside the observed window inventory"
        )
    _settings_identity(value)
    return window


def _inputs_projection(value: dict, expected_count: int) -> dict:
    descriptions = _describe_rows(value)
    order = []
    grouped: dict[str, set[str]] = {}
    for description, row in descriptions.items():
        if ": MIDI Input:" not in description:
            continue
        name, separator, flag = description.rpartition(": MIDI Input: ")
        if (
            not separator
            or not name
            or name != name.strip()
            or flag not in inputs.FLAGS
        ):
            raise ValueError("ambiguous input checkbox description")
        if name not in grouped:
            grouped[name] = set()
            order.append(name)
        if flag in grouped[name]:
            raise ValueError("duplicate input checkbox description")
        grouped[name].add(flag)
        if not row["enabled"] and row["value"]:
            raise ValueError("disabled On input flag cannot be restored")
    if len(grouped) != expected_count or any(
        flags != set(inputs.FLAGS) for flags in grouped.values()
    ):
        raise ValueError("missing, partial or unexpected input groups")
    source_window = value.get("settings_window")
    if not isinstance(source_window, dict):
        raise ValueError("input Settings window is missing")  # noqa: TRY004 -- malformed inventory follows the CLI ValueError contract
    result = {
        key: copy.deepcopy(value[key])
        for key in (
            "observed_at_utc",
            "target",
            "checkboxes",
        )
    }
    result["settings_window"] = {
        "title": source_window.get("title"),
        "identity": source_window.get("identity"),
    }
    result["bounds"] = _input_family_bounds(value)
    result.update(
        format=inputs.FORMAT,
        status="observed",
        read_only=True,
        expected_input_count=expected_count,
        input_order=order,
    )
    result["inventory_sha256"] = inputs.inventory_hash(result)
    return result


def _validate_pair(
    input_original: dict,
    sync_original: dict,
    current: dict,
    *,
    pid: int,
    bundle: str,
    input_count: int,
    output_count: int,
    approved_descriptions: tuple[str, ...] | list[str],
    max_age: float,
    now: datetime | None = None,
) -> tuple[dict[str, dict], dict[str, dict], dict[str, dict]]:
    inputs.validate_inventory(input_original, pid=pid, bundle=bundle, count=input_count)
    for inventory in (sync_original, current):
        if (
            inventory.get("format") != sync.FORMAT
            or type(inventory.get("expected_output_count")) is not int
        ):
            raise ValueError("combined restore requires complete Sync v2 inventories")
    sync.validate_baseline(
        sync_original,
        expected_pid=pid,
        expected_bundle_id=bundle,
        expected_count=output_count,
        max_age_seconds=300,
        now=now,
        allow_stale=True,
    )
    sync.validate_baseline(
        current,
        expected_pid=pid,
        expected_bundle_id=bundle,
        expected_count=output_count,
        max_age_seconds=max_age,
        now=now,
    )
    _sync_settings_window(sync_original)
    _sync_settings_window(current)
    input_rows = _describe_rows(input_original)
    original_rows = _describe_rows(sync_original)
    current_rows = _describe_rows(current)
    if set(input_rows) != set(original_rows):
        raise ValueError(
            "original input and Sync inventories have different descriptions"
        )
    for description, row in original_rows.items():
        other = input_rows[description]
        if any(row[key] != other[key] for key in ("index", "role", "enabled", "value")):
            raise ValueError("original input and Sync inventories disagree")
    if input_original["target"] != sync_original["target"]:
        raise ValueError("original input and Sync process generations differ")
    if _settings_identity(input_original) != _settings_identity(sync_original):
        raise ValueError("original input and Sync Settings identities differ")
    if not _same_bounds(
        input_original.get("bounds"),
        _input_family_bounds(sync_original),
    ):
        raise ValueError("original input and Sync bounds differ")
    if current["target"] != sync_original["target"]:
        raise ValueError("current process generation differs from original")
    if not sync._sync_bounds_match(sync_original.get("bounds"), current.get("bounds")):
        raise ValueError("current complete inventory bounds differ from original")
    if set(current_rows) != set(original_rows):
        raise ValueError("current checkbox descriptions are missing or extra")
    if (
        not isinstance(approved_descriptions, (tuple, list))
        or not approved_descriptions
    ):
        raise ValueError("one or more exact approved target descriptions are required")
    if any(
        not isinstance(item, str) or not item.strip() for item in approved_descriptions
    ):
        raise ValueError("approved target descriptions must be non-empty exact strings")
    approved = set(approved_descriptions)
    if len(approved) != len(approved_descriptions):
        raise ValueError("approved target descriptions must be unique")
    for description in approved:
        original = original_rows.get(description)
        if (
            original is None
            or original["value"] != 1
            or not description.endswith((INPUT_TRACK_SUFFIX, OUTPUT_SYNC_SUFFIX))
        ):
            raise ValueError(
                "approved target must be an exact originally-On input Track or output Sync description"
            )
    allowed = set()
    for description, original in original_rows.items():
        fresh = current_rows[description]
        if any(original[key] != fresh[key] for key in ("index", "role", "enabled")):
            raise ValueError("current checkbox role or enabled state differs")
        if description in approved:
            allowed.add(description)
            if fresh["value"] not in (0, 1):
                raise ValueError("approved originally-on flag has an invalid value")
        elif fresh["value"] != original["value"]:
            raise ValueError(
                "current inventory differs outside approved input Track/output Sync flags"
            )
    _inputs_projection(current, input_count)
    return (
        original_rows,
        current_rows,
        {description: original_rows[description] for description in allowed},
    )


def preview(
    input_original: dict,
    sync_original: dict,
    current: dict,
    *,
    pid: int,
    bundle: str,
    input_count: int,
    output_count: int,
    approved_descriptions: tuple[str, ...] | list[str],
    max_age: float = 300,
    now: datetime | None = None,
) -> dict:
    original_rows, current_rows, approved = _validate_pair(
        input_original,
        sync_original,
        current,
        pid=pid,
        bundle=bundle,
        input_count=input_count,
        output_count=output_count,
        approved_descriptions=approved_descriptions,
        max_age=max_age,
        now=now,
    )
    del original_rows
    actions = []
    for description in sorted(
        approved,
        key=lambda item: (
            0 if item.endswith(INPUT_TRACK_SUFFIX) else 1,
            item,
        ),
    ):
        fresh = current_rows[description]
        if fresh["value"] == 0:
            actions.append(
                {
                    "family": "input-track"
                    if description.endswith(INPUT_TRACK_SUFFIX)
                    else "output-sync",
                    "description": description,
                    "previous_value": 0,
                    "desired_value": 1,
                    "control_identity": fresh["identity"],
                }
            )
    return {
        "format": FORMAT,
        "status": "preview",
        "read_only": True,
        "target": current["target"],
        "approved_descriptions": sorted(approved),
        "original_input_sha256": _inventory_sha256(input_original),
        "original_sync_sha256": _inventory_sha256(sync_original),
        "current_inventory_sha256": _inventory_sha256(current),
        "settings_window_identity_changed": _settings_identity(sync_original)
        != _settings_identity(current),
        "checkbox_identity_set_changed": [
            row["identity"] for row in sync_original["checkboxes"]
        ]
        != [row["identity"] for row in current["checkboxes"]],
        "actions": actions,
    }


def _observe(pid: int, bundle: str, output_count: int) -> dict:
    return sync.run_live_midi_sync(
        pid,
        expected_bundle_id=bundle,
        expected_count=output_count,
    )


def _family_baseline(
    current: dict, description: str, family: str, original_value: int, input_count: int
) -> dict:
    baseline = copy.deepcopy(current)
    row = next(
        row for row in baseline["checkboxes"] if row["description"] == description
    )
    row["value"] = original_value
    if family == "input-track":
        return _inputs_projection(baseline, input_count)
    for output in baseline["outputs"]:
        if output["description"] == description:
            output["value"] = original_value
            output["identity"] = row["identity"]
            output["index"] = row["index"]
    return baseline


def _action_call(
    family: str,
    pid: int,
    bundle: str,
    input_count: int,
    output_count: int,
    baseline_path: Path,
    current_path: Path,
    receipt_path: Path,
) -> dict:
    if family == "input-track":
        return inputs.run_live_midi_inputs(
            pid,
            expected_bundle_id=bundle,
            expected_count=input_count,
            action="restore",
            baseline_path=baseline_path,
            historical_current_path=current_path,
            output_path=receipt_path,
            execute=True,
        )
    return sync.run_live_midi_sync(
        pid,
        expected_bundle_id=bundle,
        expected_count=output_count,
        action="restore",
        baseline_path=baseline_path,
        historical_current_path=current_path,
        output_path=receipt_path,
        execute=True,
    )


def _require_exact_action_receipt(native: dict, description: str) -> None:
    actions = native.get("actions")
    attempted = [
        row
        for row in actions or []
        if isinstance(row, dict) and row.get("attempted") is True
    ]
    if (
        native.get("status") != "complete"
        or native.get("manual_inspection_required") is not False
        or not isinstance(actions, list)
        or len(attempted) != 1
        or attempted[0].get("description") != description
        or type(attempted[0].get("desired_value")) is not int
        or attempted[0].get("desired_value") != 1
        or attempted[0].get("outcome") != "known"
        or type(attempted[0].get("actual_value")) is not int
        or attempted[0].get("actual_value") != 1
    ):
        raise ValueError(
            "native receipt does not prove exactly the approved single action"
        )


def run_combined_restore(
    pid: int,
    *,
    expected_bundle_id: str,
    expected_input_count: int,
    expected_output_count: int,
    approved_descriptions: tuple[str, ...] | list[str],
    input_baseline_path: Path,
    sync_baseline_path: Path,
    current_inventory_path: Path,
    receipt_path: Path | None = None,
    execute: bool = False,
    max_baseline_age_seconds: float = 300,
) -> dict:
    if (
        type(pid) is not int
        or not 1 <= pid <= 2_147_483_647
        or not isinstance(expected_bundle_id, str)
        or not expected_bundle_id.strip()
        or type(expected_input_count) is not int
        or not 1 <= expected_input_count <= 128
        or type(expected_output_count) is not int
        or not 1 <= expected_output_count <= 128
        or isinstance(max_baseline_age_seconds, bool)
        or not isinstance(max_baseline_age_seconds, (int, float))
        or not math.isfinite(max_baseline_age_seconds)
        or not 0 < max_baseline_age_seconds <= 300
    ):
        raise ValueError(
            "exact PID, bundle, independent input/output counts and freshness are required"
        )
    original_input, raw_input = _read_json(
        input_baseline_path, "original input baseline"
    )
    original_sync, raw_sync = _read_json(sync_baseline_path, "original Sync baseline")
    current, raw_current = _read_json(current_inventory_path, "fresh current inventory")
    report = preview(
        original_input,
        original_sync,
        current,
        pid=pid,
        bundle=expected_bundle_id,
        input_count=expected_input_count,
        output_count=expected_output_count,
        approved_descriptions=approved_descriptions,
        max_age=max_baseline_age_seconds,
    )
    report["original_input_sha256"] = _sha256(raw_input)
    report["original_sync_sha256"] = _sha256(raw_sync)
    report["current_inventory_sha256"] = _sha256(raw_current)
    if not execute:
        return report
    if receipt_path is None:
        raise ValueError("--execute requires a new receipt path")
    if (
        not receipt_path.is_absolute()
        or receipt_path.exists()
        or receipt_path.is_symlink()
    ):
        raise ValueError("receipt path must be a new absolute path")
    receipt = dict(report)
    receipt.update(
        format=RECEIPT_FORMAT,
        status="stopped",
        read_only=False,
        started_at_utc=_now(),
        phase="live-preflight",
        actions=[
            action
            | {"attempted": False, "outcome": "not_attempted", "actual_value": None}
            for action in report["actions"]
        ],
        manual_inspection_required=False,
        error="live preflight has not completed; no native action was attempted",
    )
    identity = sync._write_new_json(receipt_path, receipt)
    started = time.monotonic()
    original_identities = None

    def originals_unchanged() -> None:
        if original_identities is None:
            raise ValueError("original baseline file identities are unavailable")
        for path, raw, file_identity in zip(
            (input_baseline_path, sync_baseline_path),
            (raw_input, raw_sync),
            original_identities,
            strict=True,
        ):
            details = path.lstat()
            if (
                stat.S_ISLNK(details.st_mode)
                or not stat.S_ISREG(details.st_mode)
                or (details.st_dev, details.st_ino) != file_identity
                or path.read_bytes() != raw
            ):
                raise ValueError(
                    "immutable original baseline changed during combined restore"
                )

    try:
        original_identities = (
            (input_baseline_path.lstat().st_dev, input_baseline_path.lstat().st_ino),
            (sync_baseline_path.lstat().st_dev, sync_baseline_path.lstat().st_ino),
        )
        originals_unchanged()
        live = _observe(pid, expected_bundle_id, expected_output_count)
        expected_values = {
            description: row["value"]
            for description, row in _describe_rows(current).items()
        }
        _, live_rows, _ = _validate_pair(
            original_input,
            original_sync,
            live,
            pid=pid,
            bundle=expected_bundle_id,
            input_count=expected_input_count,
            output_count=expected_output_count,
            approved_descriptions=approved_descriptions,
            max_age=max_baseline_age_seconds,
        )
        if {
            description: row["value"] for description, row in live_rows.items()
        } != expected_values:
            raise ValueError("live state changed after supplied fresh inventory")
        expected_values = {
            description: row["value"] for description, row in live_rows.items()
        }
        original_rows = _describe_rows(original_sync)
        receipt["actions"] = [
            {
                "family": item["family"],
                "description": item["description"],
                "previous_value": item["previous_value"],
                "desired_value": 1,
                "control_identity": live_rows[item["description"]]["identity"],
                "attempted": False,
                "outcome": "not_attempted",
                "actual_value": None,
            }
            for item in report["actions"]
        ]
        for action in receipt["actions"]:
            originals_unchanged()
            if time.monotonic() - started >= MAX_SECONDS:
                raise ValueError("combined restore action deadline exceeded")
            live = _observe(pid, expected_bundle_id, expected_output_count)
            _, live_rows, _ = _validate_pair(
                original_input,
                original_sync,
                live,
                pid=pid,
                bundle=expected_bundle_id,
                input_count=expected_input_count,
                output_count=expected_output_count,
                approved_descriptions=approved_descriptions,
                max_age=max_baseline_age_seconds,
            )
            state = {
                description: row["value"] for description, row in live_rows.items()
            }
            if state != expected_values:
                raise ValueError("full Live checkbox state drifted before action")
            description = action["description"]
            if live_rows[description]["value"] != 0:
                raise ValueError(
                    "approved control is no longer in the planned Off state"
                )
            baseline = _family_baseline(
                live,
                description,
                action["family"],
                original_rows[description]["value"],
                expected_input_count,
            )
            with tempfile.TemporaryDirectory(prefix="live-midi-combined-") as directory:
                base_path = Path(directory) / "fresh-family-baseline.json"
                current_path = Path(directory) / "fresh-current-inventory.json"
                family_receipt = Path(directory) / "family-receipt.json"
                sync._write_new_json(base_path, baseline)
                family_current = (
                    _inputs_projection(live, expected_input_count)
                    if action["family"] == "input-track"
                    else live
                )
                sync._write_new_json(current_path, family_current)
                action.update(attempted=True, outcome="unknown")
                receipt.update(
                    phase=f"press:{action['family']}",
                    manual_inspection_required=True,
                    error="action outcome is unresolved until native readback completes",
                )
                identity = sync._replace_owned_json(receipt_path, identity, receipt)
                native = _action_call(
                    action["family"],
                    pid,
                    expected_bundle_id,
                    expected_input_count,
                    expected_output_count,
                    base_path,
                    current_path,
                    family_receipt,
                )
                action["native_receipt"] = native
                _require_exact_action_receipt(native, description)
            expected_values[description] = 1
            action.update(outcome="known", actual_value=1)
            receipt.update(
                phase="post-action-verification",
                error="post-action verification pending",
            )
            identity = sync._replace_owned_json(receipt_path, identity, receipt)
            verified = _observe(pid, expected_bundle_id, expected_output_count)
            _, verified_rows, _ = _validate_pair(
                original_input,
                original_sync,
                verified,
                pid=pid,
                bundle=expected_bundle_id,
                input_count=expected_input_count,
                output_count=expected_output_count,
                approved_descriptions=approved_descriptions,
                max_age=max_baseline_age_seconds,
            )
            if {
                description: row["value"] for description, row in verified_rows.items()
            } != expected_values:
                raise ValueError(
                    "post-action full inventory differs from the single approved change"
                )
        final = _observe(pid, expected_bundle_id, expected_output_count)
        originals_unchanged()
        _, final_rows, _ = _validate_pair(
            original_input,
            original_sync,
            final,
            pid=pid,
            bundle=expected_bundle_id,
            input_count=expected_input_count,
            output_count=expected_output_count,
            approved_descriptions=approved_descriptions,
            max_age=max_baseline_age_seconds,
        )
        target_values = {
            description: row["value"] for description, row in original_rows.items()
        }
        if {
            description: row["value"] for description, row in final_rows.items()
        } != target_values:
            raise ValueError("final combined MIDI preference state is not exact")
        receipt.update(
            status="complete",
            phase="complete",
            error=None,
            finished_at_utc=_now(),
            manual_inspection_required=False,
            final_inventory_sha256=_inventory_sha256(final),
        )
    except (ValueError, OSError, TimeoutError, RuntimeError) as error:
        receipt.update(
            status="stopped",
            phase=receipt.get("phase", "preflight"),
            error=str(error),
            finished_at_utc=_now(),
            manual_inspection_required=any(
                action["attempted"] for action in receipt["actions"]
            ),
        )
    sync._replace_owned_json(receipt_path, identity, receipt)
    return receipt
