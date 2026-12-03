"""Read-only extraction of one named device state from a saved Ableton Set."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from .ableton_set import MAX_SET_XML_BYTES, _local_file_report, _read_set


def _element_path(element: ET.Element, parents: dict[ET.Element, ET.Element]) -> str:
    """Return a stable, local-to-Set path that disambiguates repeated device IDs."""
    parts: list[str] = []
    current = element
    while current in parents:
        parent = parents[current]
        same_tag = [child for child in parent if child.tag == current.tag]
        parts.append(f"{current.tag}[{same_tag.index(current)}]")
        current = parent
    return "/" + "/".join(reversed(parts))


def _direct_value(element: ET.Element, tag: str) -> str | None:
    child = element.find(tag)
    if child is None:
        return None
    return child.attrib.get("Value")


def _device_track(
    device: ET.Element, parents: dict[ET.Element, ET.Element]
) -> ET.Element | None:
    current = parents.get(device)
    while current is not None:
        if current.tag in {
            "MidiTrack",
            "AudioTrack",
            "GroupTrack",
            "ReturnTrack",
            "MasterTrack",
        }:
            return current
        current = parents.get(current)
    return None


def _parse_set_tree(xml_bytes: bytes) -> ET.Element:
    try:
        xml_text = xml_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Set XML must be UTF-8") from exc
    upper = xml_text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValueError("DTD and entity declarations are unsupported in Set XML")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"selected .als Set XML is malformed: {exc}") from exc
    if root.tag != "Ableton" or len(root.findall("./LiveSet")) != 1:
        raise ValueError("unsupported Set XML schema; expected one Ableton/LiveSet")
    if any(
        not isinstance(element.tag, str) or element.tag.startswith("{")
        for element in root.iter()
    ):
        raise ValueError("namespaced or non-text XML tags are unsupported")
    return root


def _decode_device_blob(device: ET.Element, named_state: str) -> dict:
    slots = device.findall("./BlobSlot")
    if not slots:
        return {"status": "absent", "blob_slot_count": 0}
    if len(slots) != 1:
        return {"status": "ambiguous", "blob_slot_count": len(slots)}
    blobs = slots[0].findall("./Value/MxDBlob/Blob")
    if len(blobs) != 1:
        return {
            "status": "absent" if not blobs else "ambiguous",
            "blob_count": len(blobs),
        }
    encoded = blobs[0].text or ""
    try:
        raw = bytes.fromhex(encoded)
    except ValueError as exc:
        raise ValueError("selected device blob is not valid hexadecimal bytes") from exc
    if len(raw) > MAX_SET_XML_BYTES:
        raise ValueError("selected device blob exceeds the Set XML size limit")
    payload = raw.rstrip(b"\x00")
    try:
        outer = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            "selected device blob is not a NUL-terminated UTF-8 JSON object"
        ) from exc
    if not isinstance(outer, dict):
        raise ValueError("selected device blob JSON must be an object")  # noqa: TRY004 - malformed saved data is a user-facing validation error.
    blob_element = slots[0].find("./Value/MxDBlob")
    blob_id = blob_element.get("Id") if blob_element is not None else None
    if named_state not in outer:
        return {
            "status": "named_state_absent",
            "named_state": named_state,
            "blob_id": blob_id,
            "blob_bytes": len(raw),
            "blob_sha256": hashlib.sha256(raw).hexdigest(),
        }
    value = outer[named_state]
    value_kind = "string"
    if isinstance(value, list):
        if len(value) == 1 and isinstance(value[0], str):
            value = value[0]
            value_kind = "single_string_list"
        elif len(value) == 2 and value[0] == "symbol" and isinstance(value[1], str):
            value = value[1]
            value_kind = "symbol_string_pair"
        else:
            raise ValueError(
                f"named state {named_state!r} must be a string, one-item string list, or symbol/string pair"
            )
    if not isinstance(value, str):
        raise ValueError(  # noqa: TRY004 - malformed saved data is a user-facing validation error.
            f"named state {named_state!r} must be a string, one-item string list, or symbol/string pair"
        )
    return {
        "status": "empty" if value == "" else "present",
        "named_state": named_state,
        "value_kind": value_kind,
        "value": value,
        "blob_id": blob_id,
        "blob_bytes": len(raw),
        "blob_sha256": hashlib.sha256(raw).hexdigest(),
        "trailing_nul_bytes": len(raw) - len(raw.rstrip(b"\x00")),
    }


def _file_reference_report(reference: ET.Element, set_path: Path) -> dict:
    stored_path = _direct_value(reference, "Path")
    relative_path = _direct_value(reference, "RelativePath")
    relative_path_type = _direct_value(reference, "RelativePathType")
    literal = _local_file_report(stored_path) if stored_path else None
    candidates = []
    if stored_path:
        candidates.append(
            {
                "kind": "literal_stored_path_value",
                "path": stored_path,
                "basis": "FileRef Path.Value; no Ableton selection inferred",
                "file": literal,
            }
        )
    relative_candidate = None
    relative_candidate_status = "not_computed"
    if relative_path_type == "3" and relative_path:
        relative = Path(relative_path)
        project_root = set_path.parent.resolve()
        if relative.is_absolute():
            relative_candidate_status = "relative_path_is_absolute"
        else:
            candidate = (project_root / relative).resolve(strict=False)
            try:
                candidate.relative_to(project_root)
            except ValueError:
                relative_candidate_status = "outside_set_directory"
            else:
                relative_candidate = str(candidate)
                relative_candidate_status = "computed_project_relative_candidate"
                report = _local_file_report(relative_candidate)
                candidates.append(
                    {
                        "kind": "project_relative_candidate_type_3",
                        "path": relative_candidate,
                        "basis": "Set parent + RelativePath.Value; candidate only, not Live resolution",
                        "file": report,
                    }
                )
    elif relative_path_type == "1":
        relative_candidate_status = "not_computed_type_1_semantics_unverified"
    elif relative_path:
        relative_candidate_status = "not_computed_unrecognized_relative_path_type"

    hashed = [
        item
        for item in candidates
        if item["file"] and item["file"]["status"] == "hashed"
    ]
    if len(hashed) < 2:
        comparison = "single_or_unavailable_candidate"
    else:
        left, right = hashed[:2]
        if left["file"]["resolved_path"] == right["file"]["resolved_path"]:
            comparison = "same_resolved_file"
        elif left["file"]["sha256"] == right["file"]["sha256"]:
            comparison = "distinct_paths_identical_bytes"
        else:
            comparison = "conflicting_candidate_bytes"

    return {
        "stored_path": stored_path,
        "relative_path": relative_path,
        "relative_path_type": relative_path_type,
        "original_file_size": _direct_value(reference, "OriginalFileSize"),
        "original_crc": _direct_value(reference, "OriginalCrc"),
        "relative_candidate_status": relative_candidate_status,
        "project_relative_candidate": relative_candidate,
        "path_candidates": candidates,
        "candidate_comparison": comparison,
        "live_resolution": "not_inferred_by_this_reader",
    }


def inspect_set_device_named_state(
    path: Path,
    *,
    track_id: str,
    device_id: str,
    device_path: str,
    named_state: str,
) -> dict:
    """Read one named state blob from one exactly selected device in a saved Set.

    The track ID, per-track device ID, and full XML path are all required. The
    path selector prevents repeated device IDs in nested or sibling chains from
    being treated as globally unique. This function never writes to the Set.
    """
    if not all(
        isinstance(item, str) and item
        for item in (track_id, device_id, device_path, named_state)
    ):
        raise ValueError(
            "track ID, device ID, device path, and named state are required"
        )
    set_path, raw, xml_bytes = _read_set(path)
    root = _parse_set_tree(xml_bytes)
    parents = {child: parent for parent in root.iter() for child in parent}
    candidates = []
    for device in root.iter("MxDeviceMidiEffect"):
        track = _device_track(device, parents)
        if (
            track is None
            or track.get("Id") != track_id
            or device.get("Id") != device_id
        ):
            continue
        candidates.append((device, track, _element_path(device, parents)))
    matching = [item for item in candidates if item[2] == device_path]
    if not matching:
        if candidates:
            raise ValueError(
                "device path does not match selected track/device; available paths: "
                + ", ".join(item[2] for item in candidates)
            )
        raise ValueError("selected track/device identity is absent")
    if len(matching) != 1:
        raise ValueError(
            f"selected track/device/path is ambiguous: {len(matching)} matches"
        )
    device, track, actual_device_path = matching[0]
    refs = device.findall("./PatchSlot/Value/MxPatchRef/FileRef")
    if len(refs) != 1:
        raise ValueError(
            f"selected device must have exactly one direct PatchSlot FileRef; found {len(refs)}"
        )
    reference = refs[0]
    raw_path = _direct_value(reference, "Path")
    if not raw_path:
        raise ValueError("selected device FileRef has no non-empty Path Value")
    file_reference = _file_reference_report(reference, set_path)
    track_name = None
    name_element = track.find("./Name/EffectiveName")
    if name_element is None:
        name_element = track.find("./Name/UserName")
    if name_element is not None:
        track_name = name_element.get("Value")
    return {
        "schema": "codex-devtools-ableton-set-device-named-state-v1",
        "set_path": str(set_path),
        "set_sha256": hashlib.sha256(raw).hexdigest(),
        "set_bytes": len(raw),
        "track": {"tag": track.tag, "id": track_id, "name": track_name},
        "device": {"tag": device.tag, "id": device_id, "xml_path": actual_device_path},
        "patch_file": file_reference,
        "state": _decode_device_blob(device, named_state),
        "read_only": True,
    }


def list_set_device_named_state_targets(path: Path) -> dict:
    """List exact local device identities and reference metadata in one saved Set."""
    set_path, raw, xml_bytes = _read_set(path)
    root = _parse_set_tree(xml_bytes)
    parents = {child: parent for parent in root.iter() for child in parent}
    targets = []
    for device in root.iter("MxDeviceMidiEffect"):
        track = _device_track(device, parents)
        if track is None:
            continue
        name = None
        name_element = track.find("./Name/EffectiveName")
        if name_element is None:
            name_element = track.find("./Name/UserName")
        if name_element is not None:
            name = name_element.get("Value")
        refs = []
        for ref in device.findall("./PatchSlot/Value/MxPatchRef/FileRef"):
            refs.append(_file_reference_report(ref, set_path))
        targets.append(
            {
                "track_id": track.get("Id"),
                "track_name": name,
                "device_id": device.get("Id"),
                "device_path": _element_path(device, parents),
                "patch_file_refs": refs,
                "blob_slot_count": len(device.findall("./BlobSlot")),
            }
        )
    return {
        "schema": "codex-devtools-ableton-set-device-state-targets-v1",
        "set_path": str(set_path),
        "set_sha256": hashlib.sha256(raw).hexdigest(),
        "targets": targets,
        "read_only": True,
    }
