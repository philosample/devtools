"""Read-only static checks for built AMXD files.

Nothing here runs Max, Live, JavaScript, or gen~ code. Findings describe the
saved patcher graph only; they are not runtime, host, or sound-behavior proof.
Archive decoding and cord/port validation are reused from ``maxfiles``.
"""

from __future__ import annotations

import re
from pathlib import Path

from .maxfiles import decode_file, graph_report, walk_patchers

SHARED_NAME_OBJECTS = frozenset(
    {
        "send",
        "s",
        "receive",
        "r",
        "send~",
        "receive~",
        "buffer~",
        "table",
        "coll",
        "pattr",
    }
)
SHARED_PREFIX = "---"
GATE_OBJECTS = frozenset({"gate", "selector~"})
_INTEGER = re.compile(r"[+-]?\d+")


def _operator(box: dict) -> str:
    text = box.get("text")
    if box.get("maxclass") != "newobj" or not isinstance(text, str):
        return ""
    tokens = text.split()
    return tokens[0] if tokens else ""


def _positional_args(box: dict) -> list[str]:
    """Object arguments before the first ``@attribute``, as Max writes them."""
    tokens = box["text"].split()[1:]
    end = next(
        (i for i, token in enumerate(tokens) if token.startswith("@")), len(tokens)
    )
    return tokens[:end]


def _is_live_object(box: dict) -> bool:
    maxclass = box.get("maxclass")
    return (isinstance(maxclass, str) and maxclass.startswith("live.")) or _operator(
        box
    ).startswith("live.")


def _stored_initial(box: dict) -> bool | None:
    """Return None for non-parameters, else whether an initial value is stored."""
    saved = box.get("saved_attribute_attributes")
    valueof = saved.get("valueof") if isinstance(saved, dict) else None
    if box.get("parameter_enable") != 1 and not isinstance(valueof, dict):
        return None
    if not isinstance(valueof, dict):
        return False
    initial = valueof.get("parameter_initial")
    return (
        isinstance(initial, list)
        and len(initial) > 0
        and valueof.get("parameter_initial_enable") == 1
    )


def _selector_has_default(op: str, box: dict) -> bool:
    """A selector~ second positional integer is taken as its initial input.

    gate has no selection-default argument in this rule set (its argument is the
    output count), so an unconnected gate control inlet is always reported.
    """
    if op != "selector~":
        return False
    args = _positional_args(box)
    return len(args) >= 2 and _INTEGER.fullmatch(args[1]) is not None


def _check_patcher(path: str, patcher: dict, result: dict) -> None:
    raw_boxes, raw_lines = patcher.get("boxes", []), patcher.get("lines", [])
    if not isinstance(raw_boxes, list) or not isinstance(raw_lines, list):
        return  # graph_report already diagnoses malformed arrays.
    connected = set()
    for item in raw_lines:
        line = item.get("patchline") if isinstance(item, dict) else None
        dest = line.get("destination") if isinstance(line, dict) else None
        if (
            isinstance(dest, list)
            and len(dest) == 2
            and isinstance(dest[0], str)
            and type(dest[1]) is int
        ):
            connected.add((dest[0], dest[1]))
    # send/receive names inside gen are local to that gen patcher.
    in_gen = str(patcher.get("classnamespace", "")).endswith(".gen")
    for item in raw_boxes:
        box = item.get("box") if isinstance(item, dict) else None
        if not isinstance(box, dict):
            continue
        box_id = box.get("id")
        where = f"{path}: box {box_id!r}"
        op = _operator(box)
        if not in_gen and op in SHARED_NAME_OBJECTS:
            args = _positional_args(box)
            if args and not args[0].startswith(SHARED_PREFIX):
                result["warnings"].append(
                    f"{where} {op} {args[0]!r}: shared name is not prefixed {SHARED_PREFIX!r}"
                )
        if _is_live_object(box) and _stored_initial(box) is False:
            label = op or str(box.get("maxclass"))
            result["warnings"].append(
                f"{where} {label}: live parameter has no stored initial value"
            )
        if (
            op in GATE_OBJECTS
            and isinstance(box_id, str)
            and (box_id, 0) not in connected
            and not _selector_has_default(op, box)
        ):
            result["warnings"].append(
                f"{where} {op}: control inlet 0 is unconnected and has no argument default"
            )
        if box.get("maxclass") == "codebox":
            code = box.get("code")
            result["info"].append(
                {
                    "kind": "codebox",
                    "path": path,
                    "id": box_id,
                    "code_present": isinstance(code, str) and bool(code.strip()),
                }
            )


def check_amxd(path: Path) -> dict:
    """Run every static check on one file; decoding failures become errors."""
    result: dict = {
        "path": str(path),
        "format": None,
        "graph": None,
        "errors": [],
        "warnings": [],
        "info": [],
    }
    try:
        fmt, _, patch = decode_file(path.read_bytes())
    except (OSError, ValueError) as exc:
        result["errors"].append(f"unreadable AMXD: {exc}")
        return result
    result["format"] = fmt
    if fmt != "amxd":
        result["errors"].append(f"expected an AMXD wrapper, found {fmt}")
    if patch is None:
        result["errors"].append("no readable root patch JSON")
        return result
    graph = graph_report(patch)
    result["graph"] = graph["counts"]
    result["errors"].extend(graph["errors"])
    root = patch.get("patcher", patch)
    if not isinstance(root, dict):
        return result
    for patcher_path, patcher in walk_patchers(root):
        _check_patcher(patcher_path, patcher, result)
    return result


def check_files(paths: list[Path]) -> dict:
    files = [check_amxd(path) for path in paths]
    return {
        "files": files,
        "summary": {
            "files": len(files),
            "errors": sum(len(item["errors"]) for item in files),
            "warnings": sum(len(item["warnings"]) for item in files),
            "codeboxes": sum(
                1
                for item in files
                for info in item["info"]
                if info["kind"] == "codebox"
            ),
        },
    }
