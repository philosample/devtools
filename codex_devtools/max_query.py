"""Read-only queries over Max patch graphs: objects, cords, Live parameters, diffs.

Reuses the archive decoding and subpatcher walk in ``maxfiles``. Nothing here
runs Max, Live, or any patch code; results describe the saved graph only.

``--diff`` compares every key by default. Only the keys in ``LAYOUT_KEYS`` are
treated as placement and are ignored unless ``--layout`` is given.
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .maxfiles import decode_file, sha256, walk_patchers

# Keys that only place boxes, patchers, or windows. Explicit on purpose: every
# other key is compared.
LAYOUT_KEYS = ("patching_rect", "presentation_rect", "rect")
PARAM_PREFIX = "parameter_"
PARAM_TYPES = {0: "float", 1: "int", 2: "enum"}
TEXT_WIDTH = 80
VALUE_WIDTH = 60
MISSING = object()


@dataclass
class _Patcher:
    path: str
    scope: tuple
    raw: dict
    boxes: list
    lines: list


@dataclass
class _Loaded:
    data: bytes
    fmt: str
    entries: list
    document: dict
    patchers: list

    @property
    def wrapped(self) -> bool:
        return "patcher" in self.document


def _load(path: Path) -> _Loaded:
    data = path.read_bytes()
    fmt, entries, document = decode_file(data)
    if document is None:
        raise ValueError("archive root payload is not a Max JSON patch")
    root = document.get("patcher", document)
    if not isinstance(root, dict):
        raise ValueError("root patcher must be an object")  # noqa: TRY004 - malformed file is a user-facing error.
    labels: Counter = Counter()
    patchers = []
    for label, current in walk_patchers(root):
        labels[label] += 1
        patchers.append(
            _Patcher(
                label,
                (label, labels[label]),
                current,
                _rows(current.get("boxes"), "box"),
                _rows(current.get("lines"), "patchline"),
            )
        )
    return _Loaded(data, fmt, entries, document, patchers)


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


def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _same(before, after) -> bool:
    if before is MISSING or after is MISSING:
        return before is after
    return _canon(before) == _canon(after)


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
    return values if any(key.startswith(PARAM_PREFIX) for key in values) else None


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
    patcher_path: str | None = None,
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
    if patcher_path is not None and diff is not None:
        raise ValueError(
            "--path applies to --cords, object listings, and --params, not --diff"
        )
    name_re, text_re = _compile(name), _compile(text)
    loaded = _load(path)
    if diff is not None:
        return _diff(loaded, _load(diff), layout, limit)
    patchers = loaded.patchers
    if patcher_path is not None:
        patchers = [p for p in patchers if p.path == patcher_path]
        if not patchers:
            return 1, _page([], limit, f"no patcher {patcher_path!r}")
    if cords is not None:
        return _cords(patchers, cords, limit, path)
    if params:
        return _params(patchers, name_re, limit)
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


def _cords(patchers, target: str, limit: int, file: Path):
    hits = [(p, box) for p in patchers for box in p.boxes if _is_target(box, target)]
    if not hits:
        return 1, _page([], limit, f"no object matches {target!r}")
    if len(hits) > 1:
        records = [_object_record(p.path, box) for p, box in hits]
        return 2, _page(records, limit, _ambiguity(target, hits, file))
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


def _ambiguity(target: str, hits, file: Path) -> str:
    """Name each candidate with a command that selects it (--path, or its id when the path repeats)."""
    per_path = Counter(patcher.path for patcher, _ in hits)
    lines = [
        f"ambiguous {target!r}: {len(hits)} candidates; rerun with --path to choose one:"
    ]
    for patcher, box in hits:
        if per_path[patcher.path] == 1:
            selector = target
        elif box.get("id") is not None:
            selector = str(box.get("id"))
        else:
            lines.append(
                f"  not selectable: {_describe(box)} has no id and shares path {patcher.path!r}"
            )
            continue
        lines.append(
            f"  python3 -m codex_devtools max query {shlex.quote(str(file))} "
            f"--cords {shlex.quote(selector)} --path {shlex.quote(patcher.path)}"
            f"  # {_describe(box)}"
        )
    return "\n".join(lines)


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


# --- diff -------------------------------------------------------------------


def _show(value) -> str:
    if value is MISSING:
        return "-"
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return text if len(text) <= VALUE_WIDTH else text[: VALUE_WIDTH - 1] + "…"


def _leaves(old, new, prefix: tuple = ()):
    """Yield (path, before, after) for each differing leaf. Dict keys recurse."""
    old_dict, new_dict = isinstance(old, dict), isinstance(new, dict)
    if (old_dict and (new_dict or (new is MISSING and old))) or (
        new_dict and old is MISSING and new
    ):
        left = old if old_dict else {}
        right = new if new_dict else {}
        for key in sorted(set(left) | set(right), key=str):
            yield from _leaves(
                left.get(key, MISSING), right.get(key, MISSING), (*prefix, key)
            )
        return
    if not _same(old, new):
        yield prefix, old, new


def _display(path: tuple) -> str:
    if path and path[0] in ("box", "patchline"):
        path = path[1:]
    return ".".join(str(part) for part in path) or "-"


def _is_layout(path: tuple) -> bool:
    if path and path[0] in ("box", "patchline"):
        path = path[1:]
    return len(path) == 1 and path[0] in LAYOUT_KEYS


def _object_skip(path: tuple) -> bool:
    """Sub-patchers are compared as patchers; Live parameter keys as param lines."""
    if len(path) > 2 and path[:2] == ("box", "patcher"):
        return True
    return (
        len(path) > 3
        and path[:3] == ("box", "saved_attribute_attributes", "valueof")
        and str(path[3]).startswith(PARAM_PREFIX)
    )


def _leaf_changes(old, new, layout: bool, skip=None):
    """Return (changes, layout_hit). Layout-only changes are dropped unless ``layout``."""
    changes, layout_hit = [], False
    for path, before, after in _leaves(old, new):
        if skip is not None and skip(path):
            continue
        if _is_layout(path):
            layout_hit = True
            if not layout:
                continue
        changes.append((path, before, after))
    return changes, layout_hit


def _detail(changes) -> str:
    return "; ".join(
        f"{_display(path)} {_show(before)} -> {_show(after)}"
        for path, before, after in changes
    )


def _rec(kind: str, change: str, path: str, line: str) -> dict:
    return {"kind": kind, "change": change, "path": path, "line": line}


def _body(raw: dict) -> dict:
    return {
        key: value
        for key, value in raw.items()
        if not (key in ("boxes", "lines") and isinstance(value, list))
    }


def _keyed_patchers(loaded: _Loaded) -> dict:
    return {patcher.scope: patcher for patcher in loaded.patchers}


def _identity(item, wrapper: str) -> tuple:
    row = item.get(wrapper) if isinstance(item, dict) else None
    if isinstance(row, dict):
        if wrapper == "box":
            return ("box", _canon(row.get("id")))
        return ("patchline", _canon(row.get("source")), _canon(row.get("destination")))
    return ("raw", _canon(item))


def _keyed_items(loaded: _Loaded, wrapper: str) -> dict:
    """Boxes or cords keyed by (patcher, identity, occurrence). Malformed items keep their bytes."""
    raw_key = "boxes" if wrapper == "box" else "lines"
    keyed = {}
    for patcher in loaded.patchers:
        items = patcher.raw.get(raw_key)
        if not isinstance(items, list):
            continue
        seen: Counter = Counter()
        for item in items:
            identity = _identity(item, wrapper)
            seen[identity] += 1
            keyed[(patcher.scope, identity, seen[identity])] = (patcher.path, item)
    return keyed


def _item_text(item) -> str:
    row = item.get("box") if isinstance(item, dict) else None
    if isinstance(row, dict):
        return _describe(row)
    return f"raw {_canon(item)}"


def _cord_text(path: str, item) -> str:
    line = item.get("patchline") if isinstance(item, dict) else None
    if not isinstance(line, dict):
        return f"{path} {_canon(item)}"
    source = _endpoint(line.get("source"))
    destination = _endpoint(line.get("destination"))
    if source is None or destination is None:
        return f"{path} {_canon(line)}"
    return f"{path} {source[0]}:{source[1]} -> {destination[0]}:{destination[1]}"


def _container_lines(old: _Loaded, new: _Loaded) -> list[str]:
    lines = []
    if _kind(old) != _kind(new):
        lines.append(f"~ container {_kind(old)} -> {_kind(new)}")
    old_wrap, new_wrap = _wrapper(old.data), _wrapper(new.data)
    if old_wrap is not None and new_wrap is not None and old_wrap != new_wrap:
        lines.append(
            f"~ container wrapper: tag {old_wrap[0]!r} -> {new_wrap[0]!r}, "
            f"meta {old_wrap[1].hex()} -> {new_wrap[1].hex()}"
        )
    if old.entries and new.entries and old.entries[0]["name"] != new.entries[0]["name"]:
        lines.append(
            f"~ container root entry: {old.entries[0]['name']} -> {new.entries[0]['name']}"
        )
    old_deps, new_deps = _dependencies(old), _dependencies(new)
    for name in old_deps.keys() - new_deps.keys():
        lines.append(f"- dependency {name}")
    for name in new_deps.keys() - old_deps.keys():
        lines.append(f"+ dependency {name}")
    for name in sorted(old_deps.keys() & new_deps.keys()):
        before, after = old_deps[name], new_deps[name]
        if before != after:
            lines.append(
                f"~ dependency {name}: sha256 {before[0][:12]} -> {after[0][:12]}, "
                f"size {before[1]} -> {after[1]}"
            )
    return lines


def _kind(loaded: _Loaded) -> str:
    return loaded.fmt + (" archive" if loaded.entries else "")


def _wrapper(data: bytes):
    """Device tag and meta value of an ampf wrapper; None for other files."""
    if data[:4] != b"ampf":
        return None
    return data[8:12], data[20:24]


def _dependencies(loaded: _Loaded) -> dict:
    """Entries after the root patch, keyed by name: (sha256, size)."""
    return {
        entry["name"]: (sha256(entry["data"]), len(entry["data"]))
        for entry in loaded.entries[1:]
    }


def _document_records(old: _Loaded, new: _Loaded) -> list[dict]:
    if old.wrapped != new.wrapped:
        label = {True: "patcher-wrapped", False: "bare"}
        return [
            _rec(
                "document",
                "changed",
                "-",
                f"~ document wrapper: {label[old.wrapped]} -> {label[new.wrapped]}",
            )
        ]
    if not old.wrapped:
        return []

    def body(document):
        return {key: value for key, value in document.items() if key != "patcher"}

    changes, _ = _leaf_changes(body(old.document), body(new.document), True)
    return [
        _rec(
            "document",
            "changed",
            "-",
            f"~ document {_display(path)}: {_show(before)} -> {_show(after)}",
        )
        for path, before, after in changes
    ]


def _patcher_records(old: _Loaded, new: _Loaded, layout: bool):
    records, hits = [], 0
    old_p, new_p = _keyed_patchers(old), _keyed_patchers(new)
    for key, patcher in old_p.items():
        if key not in new_p:
            records.append(
                _rec("patcher", "removed", patcher.path, f"- patcher {patcher.path}")
            )
    for key, patcher in new_p.items():
        if key not in old_p:
            records.append(
                _rec("patcher", "added", patcher.path, f"+ patcher {patcher.path}")
            )
    for key, before in old_p.items():
        after = new_p.get(key)
        if after is None:
            continue
        changes, layout_hit = _leaf_changes(_body(before.raw), _body(after.raw), layout)
        hits += layout_hit
        if changes:
            records.append(
                _rec(
                    "patcher",
                    "changed",
                    before.path,
                    f"~ patcher {before.path}: {_detail(changes)}",
                )
            )
    return records, hits


def _object_records(old: _Loaded, new: _Loaded, layout: bool):
    records, hits = [], 0
    old_b, new_b = _keyed_items(old, "box"), _keyed_items(new, "box")
    for key, (path, item) in old_b.items():
        if key not in new_b:
            records.append(
                _rec("object", "removed", path, f"- object {path} {_item_text(item)}")
            )
    for key, (path, item) in new_b.items():
        if key not in old_b:
            records.append(
                _rec("object", "added", path, f"+ object {path} {_item_text(item)}")
            )
    for key, (path, before) in old_b.items():
        if key not in new_b:
            continue
        _, after = new_b[key]
        changes, layout_hit = _leaf_changes(before, after, layout, skip=_object_skip)
        hits += layout_hit
        if changes:
            row = after.get("box") if isinstance(after.get("box"), dict) else {}
            line = (
                f"~ object {path} id={_id(row)} class={_class(row)}: {_detail(changes)}"
            )
            records.append(_rec("object", "changed", path, line))
    return records, hits


def _shared_order(keyed: dict, other: dict) -> dict:
    """Map each patcher scope to (path, box keys also in ``other``, in file order)."""
    order: dict = {}
    for key, (path, _) in keyed.items():
        if key in other:
            order.setdefault(key[0], [path, []])[1].append(key)
    return order


def _order_records(old: _Loaded, new: _Loaded) -> list[dict]:
    """Drawing order is file order, so a reordered shared box list is a difference.

    Only boxes present in both files count: adding or removing a box is not an
    order change. Layout keys do not affect this check.
    """
    old_b, new_b = _keyed_items(old, "box"), _keyed_items(new, "box")
    old_o, new_o = _shared_order(old_b, new_b), _shared_order(new_b, old_b)
    records = []
    for scope, (path, keys) in old_o.items():
        if scope in new_o and keys != new_o[scope][1]:
            records.append(
                _rec(
                    "patcher",
                    "changed",
                    path,
                    f"~ patcher {path}: box order changed",
                )
            )
    return records


def _cord_records(old: _Loaded, new: _Loaded) -> list[dict]:
    records = []
    old_c, new_c = _keyed_items(old, "patchline"), _keyed_items(new, "patchline")
    for key, (path, item) in old_c.items():
        if key not in new_c:
            records.append(
                _rec("cord", "removed", path, f"- cord {_cord_text(path, item)}")
            )
    for key, (path, item) in new_c.items():
        if key not in old_c:
            records.append(
                _rec("cord", "added", path, f"+ cord {_cord_text(path, item)}")
            )
    for key, (path, before) in old_c.items():
        if key not in new_c:
            continue
        _, after = new_c[key]
        changes, _ = _leaf_changes(before, after, True)
        if changes:
            records.append(
                _rec(
                    "cord",
                    "changed",
                    path,
                    f"~ cord {_cord_text(path, after)}: {_detail(changes)}",
                )
            )
    return records


def _param_map(loaded: _Loaded) -> dict:
    keyed = {}
    seen: Counter = Counter()
    for patcher in loaded.patchers:
        for box in patcher.boxes:
            values = _param(box)
            if values is None:
                continue
            name = (
                values.get("parameter_longname")
                or values.get("parameter_shortname")
                or "-"
            )
            name = name if isinstance(name, str) else _canon(name)
            seen[name] += 1
            fields = {"path": patcher.path}
            fields.update(
                (key, value)
                for key, value in values.items()
                if key.startswith(PARAM_PREFIX)
            )
            keyed[(name, seen[name])] = fields
    return keyed


def _param_records(old: _Loaded, new: _Loaded) -> list[dict]:
    records = []
    old_p, new_p = _param_map(old), _param_map(new)
    for key, fields in old_p.items():
        if key not in new_p:
            records.append(
                _rec(
                    "param",
                    "removed",
                    fields["path"],
                    f"- param {key[0]} at {fields['path']}",
                )
            )
    for key, fields in new_p.items():
        if key not in old_p:
            records.append(
                _rec(
                    "param",
                    "added",
                    fields["path"],
                    f"+ param {key[0]} at {fields['path']}",
                )
            )
    for key, before in old_p.items():
        after = new_p.get(key)
        if after is None:
            continue
        changed = [
            field
            for field in sorted(set(before) | set(after))
            if not _same(before.get(field, MISSING), after.get(field, MISSING))
        ]
        if changed:
            detail = "; ".join(
                f"{field.removeprefix(PARAM_PREFIX)} "
                f"{_show(before.get(field, MISSING))} -> {_show(after.get(field, MISSING))}"
                for field in changed
            )
            records.append(
                _rec("param", "changed", after["path"], f"~ param {key[0]}: {detail}")
            )
    return records


def _same_text(old: _Loaded, new: _Loaded, layout_count: int) -> str:
    if old.data == new.data:
        return "same"
    if layout_count:
        return f"same except layout ({layout_count})"
    names = sorted(set(_dependencies(old)) | set(_dependencies(new)))
    return (
        "same content; file bytes differ "
        f"(dependencies compared: {', '.join(names) or 'none'})"
    )


def _diff(old: _Loaded, new: _Loaded, layout: bool, limit: int):
    records = [
        _rec("container", "changed", "-", line) for line in _container_lines(old, new)
    ]
    records += _document_records(old, new)
    patcher_records, patcher_hits = _patcher_records(old, new, layout)
    object_records, object_hits = _object_records(old, new, layout)
    records += patcher_records + _order_records(old, new) + object_records
    records += _cord_records(old, new)
    records += _param_records(old, new)
    if not records:
        layout_count = 0 if layout else patcher_hits + object_hits
        return 0, {
            "results": [{"kind": "same", "line": _same_text(old, new, layout_count)}],
            "count": 0,
            "more": 0,
            "message": None,
        }
    return 1, _page(records, limit)
