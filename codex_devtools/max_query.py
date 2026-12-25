"""Read-only queries over Max patch graphs: objects, cords, Live parameters, diffs.

Reuses the archive decoding and subpatcher walk in ``maxfiles``. Nothing here
runs Max, Live, or any patch code; results describe the saved graph only.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .maxfiles import decode_file, walk_patchers

LAYOUT_KEYS = ("patching_rect", "presentation_rect")
PARAM_TYPES = {0: "float", 1: "int", 2: "enum"}
PARAM_FIELDS = (
    "longname",
    "shortname",
    "type",
    "mmin",
    "mmax",
    "initial",
    "initial_enable",
    "enum",
    "unitstyle",
    "order",
)
TEXT_WIDTH = 80
VALUE_WIDTH = 60
MISSING = object()


@dataclass
class _Patcher:
    path: str
    boxes: list
    lines: list


def load_patch(path: Path) -> list[_Patcher]:
    """Decode a device file into its patchers (root first, then inline subpatchers)."""
    _, _, patch = decode_file(path.read_bytes())
    if patch is None:
        raise ValueError("archive root payload is not a Max JSON patch")
    root = patch.get("patcher", patch)
    if not isinstance(root, dict):
        raise ValueError("root patcher must be an object")  # noqa: TRY004 - malformed file is a user-facing error.
    return [
        _Patcher(
            label,
            _rows(current.get("boxes"), "box"),
            _rows(current.get("lines"), "patchline"),
        )
        for label, current in walk_patchers(root)
    ]


def _rows(raw, key: str) -> list[dict]:
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw:
        row = item.get(key) if isinstance(item, dict) else None
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _as_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _key(value):
    """Hashable identity for an id or port value taken from untrusted JSON."""
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return value
    return json.dumps(value, sort_keys=True)


def _class(box: dict) -> str:
    text = box.get("text")
    if box.get("maxclass") == "newobj" and isinstance(text, str) and text.split():
        return text.split()[0]
    maxclass = box.get("maxclass")
    return maxclass if isinstance(maxclass, str) else "-"


def _id(box: dict) -> str:
    value = box.get("id")
    return "-" if value is None else str(value)


def _name(box: dict) -> str:
    value = box.get("varname")
    return value if isinstance(value, str) else ""


def _valueof(box: dict) -> dict:
    saved = box.get("saved_attribute_attributes")
    value = saved.get("valueof") if isinstance(saved, dict) else None
    return value if isinstance(value, dict) else {}


def _param(box: dict) -> dict | None:
    values = _valueof(box)
    return values if any(key.startswith("parameter_") for key in values) else None


def _param_names(box: dict) -> list[str]:
    values = _valueof(box)
    return [
        value
        for value in (
            values.get("parameter_longname"),
            values.get("parameter_shortname"),
        )
        if isinstance(value, str) and value
    ]


def _text(box: dict, width: int = TEXT_WIDTH) -> str:
    text = box.get("text")
    if not isinstance(text, str) or not text:
        return "-"
    if len(text) > width:
        text = text[: width - 1] + "…"
    return json.dumps(text, ensure_ascii=False)


def _describe(box: dict) -> str:
    return (
        f"id={_id(box)} class={_class(box)} text={_text(box)} name={_name(box) or '-'}"
    )


def _object_record(path: str, box: dict) -> dict:
    text = box.get("text")
    return {
        "kind": "object",
        "path": path,
        "id": _id(box),
        "class": _class(box),
        "text": text if isinstance(text, str) else None,
        "name": _name(box) or None,
        "line": f"{path} {_describe(box)}",
    }


def _compile(pattern: str | None):
    if pattern is None:
        return None
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid regex {pattern!r}: {exc}") from exc


def _page(records: list[dict], limit: int, message: str | None = None) -> dict:
    shown = records[:limit]
    return {
        "results": shown,
        "count": len(records),
        "more": len(records) - len(shown),
        "message": message,
    }


def run_query(
    path: Path,
    *,
    class_name: str | None = None,
    name: str | None = None,
    text: str | None = None,
    cords: str | None = None,
    params: bool = False,
    diff: Path | None = None,
    layout: bool = False,
    limit: int = 100,
) -> tuple[int, dict]:
    """Run one query. Returns (exit code, payload) for the CLI to print."""
    if limit < 1:
        raise ValueError("--limit must be at least 1")
    modes = [cords is not None, params, diff is not None]
    if sum(modes) > 1:
        raise ValueError("choose at most one of --cords, --params, --diff")
    if layout and diff is None:
        raise ValueError("--layout applies only with --diff")
    if (cords is not None or diff is not None) and (
        class_name is not None or name is not None or text is not None
    ):
        raise ValueError("--class, --name, and --text apply only to object listings")
    if params and (class_name is not None or text is not None):
        raise ValueError("--params accepts only --name")
    name_re, text_re = _compile(name), _compile(text)
    patchers = load_patch(path)
    if cords is not None:
        return _cords(patchers, cords, limit)
    if params:
        return _params(patchers, name_re, limit)
    if diff is not None:
        return _diff(patchers, load_patch(diff), layout, limit)
    return _objects(patchers, class_name, name_re, text_re, limit)


def _objects(patchers, class_name, name_re, text_re, limit):
    records = []
    for patcher in patchers:
        for box in patcher.boxes:
            if class_name is not None and _class(box) != class_name:
                continue
            if name_re is not None and not any(
                name_re.search(candidate)
                for candidate in (_name(box), *_param_names(box))
                if candidate
            ):
                continue
            if text_re is not None:
                value = box.get("text")
                if not isinstance(value, str) or not text_re.search(value):
                    continue
            records.append(_object_record(patcher.path, box))
    if not records:
        return 1, _page(records, limit, "no match")
    return 0, _page(records, limit)


def _is_target(box: dict, target: str) -> bool:
    if box.get("id") is not None and str(box.get("id")) == target:
        return True
    return _name(box) == target or target in _param_names(box)


def _endpoint(value):
    if not isinstance(value, list) or len(value) != 2:
        return None
    box_id, port = value
    if not isinstance(box_id, (str, int)) or isinstance(box_id, bool):
        return None
    if _as_int(port) is None:
        return None
    return box_id, port


def _cords(patchers, target: str, limit: int):
    hits = [(p, box) for p in patchers for box in p.boxes if _is_target(box, target)]
    if not hits:
        return 1, _page([], limit, f"no object matches {target!r}")
    if len(hits) > 1:
        records = [_object_record(p.path, box) for p, box in hits]
        message = (
            f"ambiguous {target!r}: {len(hits)} candidates; use an id with its path"
        )
        return 2, _page(records, limit, message)
    patcher, box = hits[0]
    box_id = box.get("id")
    by_id = {}
    for other in patcher.boxes:
        if other.get("id") is not None:
            by_id.setdefault(_key(other.get("id")), other)
    outgoing, incoming = [], []
    for line in patcher.lines:
        source = _endpoint(line.get("source"))
        destination = _endpoint(line.get("destination"))
        if source is None or destination is None:
            continue
        if source[0] == box_id:
            other = by_id.get(_key(destination[0]), {"id": destination[0]})
            text = f"out outlet {source[1]} -> inlet {destination[1]} of {_describe(other)}"
            outgoing.append(
                {
                    "kind": "cord",
                    "direction": "out",
                    "outlet": source[1],
                    "inlet": destination[1],
                    "other_id": _id(other),
                    "line": text,
                }
            )
        if destination[0] == box_id:
            other = by_id.get(_key(source[0]), {"id": source[0]})
            text = (
                f"in inlet {destination[1]} <- outlet {source[1]} of {_describe(other)}"
            )
            incoming.append(
                {
                    "kind": "cord",
                    "direction": "in",
                    "outlet": source[1],
                    "inlet": destination[1],
                    "other_id": _id(other),
                    "line": text,
                }
            )
    records = outgoing + incoming
    if not records:
        return 1, _page([], limit, f"no cords for {_describe(box)}")
    return 0, _page(records, limit)


def _param_label(values: dict) -> str:
    ptype = _as_int(values.get("parameter_type"))
    if ptype is None:
        return "-"
    return PARAM_TYPES.get(ptype, f"type{ptype}")


def _param_line(path: str, box: dict, values: dict) -> dict:
    longname = values.get("parameter_longname")
    shortname = values.get("parameter_shortname")
    order = _as_int(values.get("parameter_order"))
    unit = _as_int(values.get("parameter_unitstyle"))
    initial = values.get("parameter_initial")
    enum = values.get("parameter_enum")
    if _as_int(values.get("parameter_type")) == 2:
        choices = " | ".join(str(c) for c in enum) if isinstance(enum, list) else "-"
        span = f"choices=[{choices}]"
    else:
        span = f"range={values.get('parameter_mmin', '-')}..{values.get('parameter_mmax', '-')}"
    initial_text = (
        ", ".join(str(v) for v in initial) if isinstance(initial, list) else "-"
    )
    name = longname if isinstance(longname, str) and longname else "-"
    short = shortname if isinstance(shortname, str) and shortname else "-"
    line = (
        f"{path} order={'-' if order is None else order} name={name} short={short} "
        f"type={_param_label(values)} {span} initial={initial_text} "
        f"unit={'-' if unit is None else unit} id={_id(box)}"
    )
    return {
        "kind": "param",
        "path": path,
        "order": order,
        "name": name,
        "short": short,
        "type": _param_label(values),
        "line": line,
    }


def _params(patchers, name_re, limit):
    rows = []
    index = 0
    for patcher in patchers:
        for box in patcher.boxes:
            values = _param(box)
            if values is None:
                continue
            index += 1
            if name_re is not None:
                names = [_name(box), *_param_names(box)]
                if not any(
                    name_re.search(candidate) for candidate in names if candidate
                ):
                    continue
            order = _as_int(values.get("parameter_order"))
            rows.append(((order is None, order or 0, index), patcher.path, box, values))
    rows.sort(key=lambda row: row[0])
    records = [_param_line(path, box, values) for _, path, box, values in rows]
    if not records:
        return 1, _page(records, limit, "no parameters")
    return 0, _page(records, limit)


def _show(value) -> str:
    if value is MISSING:
        return "-"
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return text if len(text) <= VALUE_WIDTH else text[: VALUE_WIDTH - 1] + "…"


def _keyed_objects(patchers) -> dict:
    keyed = {}
    for patcher in patchers:
        seen: Counter = Counter()
        for box in patcher.boxes:
            base = (patcher.path, _key(box.get("id")))
            seen[base] += 1
            keyed[(*base, seen[base])] = box
    return keyed


def _box_changes(
    old: dict, new: dict, layout: bool
) -> list[tuple[str, object, object]]:
    ignore = {"patcher"}
    if not layout:
        ignore.update(LAYOUT_KEYS)
    if _param(old) is not None or _param(new) is not None:
        ignore.add("saved_attribute_attributes")  # reported under params instead
    changes = []
    for key in sorted((set(old) | set(new)) - ignore):
        before = old.get(key, MISSING)
        after = new.get(key, MISSING)
        if before != after:
            changes.append((key, before, after))
    return changes


def _cord_keys(patchers) -> Counter:
    keys: Counter = Counter()
    for patcher in patchers:
        for line in patcher.lines:
            source = _endpoint(line.get("source"))
            destination = _endpoint(line.get("destination"))
            if source is None or destination is None:
                continue
            keys[
                (
                    patcher.path,
                    _key(source[0]),
                    source[1],
                    _key(destination[0]),
                    destination[1],
                )
            ] += 1
    return keys


def _param_map(patchers) -> dict:
    keyed = {}
    seen: Counter = Counter()
    for patcher in patchers:
        for box in patcher.boxes:
            values = _param(box)
            if values is None:
                continue
            name = (
                values.get("parameter_longname")
                or values.get("parameter_shortname")
                or "-"
            )
            name = name if isinstance(name, str) else json.dumps(name, sort_keys=True)
            seen[name] += 1
            fields = {"path": patcher.path}
            for field in PARAM_FIELDS:
                fields[field] = values.get(f"parameter_{field}", MISSING)
            keyed[(name, seen[name])] = fields
    return keyed


def _diff(old_patchers, new_patchers, layout: bool, limit: int):
    records = []
    old_boxes, new_boxes = _keyed_objects(old_patchers), _keyed_objects(new_patchers)
    for key, box in old_boxes.items():
        if key not in new_boxes:
            records.append(
                {
                    "kind": "object",
                    "change": "removed",
                    "path": key[0],
                    "line": f"- object {key[0]} {_describe(box)}",
                }
            )
    for key, box in new_boxes.items():
        if key not in old_boxes:
            records.append(
                {
                    "kind": "object",
                    "change": "added",
                    "path": key[0],
                    "line": f"+ object {key[0]} {_describe(box)}",
                }
            )
    for key, before_box in old_boxes.items():
        if key not in new_boxes:
            continue
        after_box = new_boxes[key]
        changes = _box_changes(before_box, after_box, layout)
        if changes:
            detail = "; ".join(f"{k} {_show(a)} -> {_show(b)}" for k, a, b in changes)
            line = f"~ object {key[0]} id={_id(after_box)} class={_class(after_box)}: {detail}"
            records.append(
                {"kind": "object", "change": "changed", "path": key[0], "line": line}
            )
    old_cords, new_cords = _cord_keys(old_patchers), _cord_keys(new_patchers)
    for cord, count in (new_cords - old_cords).items():
        for _ in range(count):
            records.append(
                {
                    "kind": "cord",
                    "change": "added",
                    "path": cord[0],
                    "line": _cord_line("+", cord),
                }
            )
    for cord, count in (old_cords - new_cords).items():
        for _ in range(count):
            records.append(
                {
                    "kind": "cord",
                    "change": "removed",
                    "path": cord[0],
                    "line": _cord_line("-", cord),
                }
            )
    old_params, new_params = _param_map(old_patchers), _param_map(new_patchers)
    for key, fields in old_params.items():
        if key not in new_params:
            records.append(
                {
                    "kind": "param",
                    "change": "removed",
                    "path": fields["path"],
                    "line": f"- param {key[0]} at {fields['path']}",
                }
            )
    for key, fields in new_params.items():
        if key not in old_params:
            records.append(
                {
                    "kind": "param",
                    "change": "added",
                    "path": fields["path"],
                    "line": f"+ param {key[0]} at {fields['path']}",
                }
            )
    for key, before in old_params.items():
        after = new_params.get(key)
        if after is None:
            continue
        changed = [f for f in ("path", *PARAM_FIELDS) if before[f] != after[f]]
        if changed:
            detail = "; ".join(
                f"{f} {_show(before[f])} -> {_show(after[f])}" for f in changed
            )
            records.append(
                {
                    "kind": "param",
                    "change": "changed",
                    "path": after["path"],
                    "line": f"~ param {key[0]}: {detail}",
                }
            )
    if not records:
        return 0, {
            "results": [{"kind": "same", "line": "same"}],
            "count": 0,
            "more": 0,
            "message": None,
        }
    return 1, _page(records, limit)


def _cord_line(sign: str, cord: tuple) -> str:
    path, source_id, source_outlet, dest_id, dest_inlet = cord
    return f"{sign} cord {path} {source_id}:{source_outlet} -> {dest_id}:{dest_inlet}"
