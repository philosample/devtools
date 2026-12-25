"""Read installed Max reference pages (*.maxref.xml) for one object.

Only the structure of each page is read: inlets, outlets, messages, and
attributes with their types and defaults. Descriptions are printed only in
``--section`` mode, and clipped there. No page text is copied into the repo.
"""

from __future__ import annotations

import difflib
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REF_FOLDERS = ("max-ref", "m4l-ref")
SECTIONS = ("inlets", "outlets", "messages", "attributes")
DEFAULT_APPS_ROOT = Path("/Applications")

_PAGE_SUFFIX = ".maxref.xml"
_STANDALONE_REFPAGES = Path("Contents/Resources/C74/docs/refpages")
_LIVE_BUNDLED_REFPAGES = Path(
    "Contents/App-Resources/Max/Max.app/Contents/Resources/C74/docs/refpages"
)
_CLIP_CHARS = 240
_OPTION_CLIP_CHARS = 80
_NEAR_MATCH_LIMIT = 5


def _is_refpage_root(path: Path) -> bool:
    return any((path / folder).is_dir() for folder in REF_FOLDERS)


def _app_rank(app: Path) -> tuple[int, str]:
    if app.name == "Max.app":
        return (0, app.name)
    if app.name == "Ableton Live 12 Beta.app":
        return (1, app.name)
    return (2, app.name)


def candidate_refpage_dirs(apps_root: Path = DEFAULT_APPS_ROOT) -> list[Path]:
    """Return refpage roots inside installed apps, standalone Max first."""
    if not apps_root.is_dir():
        return []
    candidates: list[Path] = []
    for app in sorted(apps_root.glob("*.app"), key=_app_rank):
        candidates.append(app / _STANDALONE_REFPAGES)
        candidates.append(app / _LIVE_BUNDLED_REFPAGES)
    return candidates


def resolve_refpages(
    explicit: Path | None, apps_root: Path = DEFAULT_APPS_ROOT
) -> Path | None:
    """Return a refpages root holding max-ref or m4l-ref, or None.

    An explicit path is used as given and never falls back to a search.
    """
    if explicit is not None:
        root = explicit.expanduser()
        return root if _is_refpage_root(root) else None
    for candidate in candidate_refpage_dirs(apps_root):
        if _is_refpage_root(candidate):
            return candidate
    return None


def _index(root: Path) -> dict[str, Path]:
    """Map object names to pages from listings only; no user path is built."""
    pages: dict[str, Path] = {}
    for folder in REF_FOLDERS:
        for page in sorted((root / folder).glob("*" + _PAGE_SUFFIX)):
            pages.setdefault(page.name[: -len(_PAGE_SUFFIX)], page)
    return pages


def _text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def _clip(text: str, limit: int = _CLIP_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _port(element: ET.Element) -> dict[str, Any]:
    return {
        "id": element.get("id", ""),
        "type": element.get("type", ""),
        "name": element.get("name", ""),
        "digest": _text(element.find("digest")),
        "description": _text(element.find("description")),
    }


def _message(element: ET.Element) -> dict[str, Any]:
    args = [
        {
            "name": arg.get("name", ""),
            "type": arg.get("type", ""),
            "optional": arg.get("optional") in ("1", "true"),
        }
        for arg in element.findall("arglist/arg")
    ]
    return {
        "name": element.get("name", ""),
        "args": args,
        "digest": _text(element.find("digest")),
        "description": _text(element.find("description")),
    }


def _attribute(element: ET.Element) -> dict[str, Any]:
    default: str | None = None
    options: dict[str, str] = {}
    for nested in element.findall("attributelist/attribute"):
        value = nested.get("value")
        if value is None:
            continue
        key = nested.get("name", "")
        if key == "default":
            default = value
        else:
            options[key] = value
    return {
        "name": element.get("name", ""),
        "type": element.get("type", ""),
        "size": element.get("size", ""),
        "get": element.get("get", ""),
        "set": element.get("set", ""),
        "default": default,
        "options": options,
        "digest": _text(element.find("digest")),
        "description": _text(element.find("description")),
    }


def load_object(page: Path) -> dict[str, Any]:
    """Parse one reference page. Raises ParseError or ValueError if malformed."""
    root = ET.parse(page).getroot()
    if root.tag != "c74object":
        raise ValueError("root element is not c74object")
    return {
        "name": root.get("name", page.name[: -len(_PAGE_SUFFIX)]),
        "module": root.get("module", ""),
        "category": root.get("category", ""),
        "page": page,
        "inlets": [_port(e) for e in root.findall("inletlist/inlet")],
        "outlets": [_port(e) for e in root.findall("outletlist/outlet")],
        "messages": [_message(e) for e in root.findall("methodlist/method")],
        "attributes": [_attribute(e) for e in root.findall("attributelist/attribute")],
    }


def _port_line(port: dict[str, Any]) -> str:
    line = f"  {port['id']}  type={port['type'] or '-'}"
    if port["name"]:
        line += f" name={port['name']}"
    return line


def _arg_text(arg: dict[str, Any]) -> str:
    label = f"{arg['name'] or '?'}:{arg['type']}" if arg["type"] else arg["name"] or "?"
    return f"[{label}]" if arg["optional"] else label


def _signature(message: dict[str, Any]) -> str:
    return f"  {message['name']}({', '.join(_arg_text(a) for a in message['args'])})"


def _attribute_short(attribute: dict[str, Any]) -> str:
    default = attribute["default"] or "-"
    return f"  {attribute['name']}  type={attribute['type'] or '-'}  default={default}"


def _detail_lines(item: dict[str, Any]) -> list[str]:
    lines = []
    if item["digest"]:
        lines.append(f"    digest: {_clip(item['digest'])}")
    if item["description"]:
        lines.append(f"    description: {_clip(item['description'])}")
    return lines


def _attribute_full(attribute: dict[str, Any]) -> list[str]:
    lines = [
        f"  {attribute['name']}",
        "    type={} size={} get={} set={} default={}".format(
            attribute["type"] or "-",
            attribute["size"] or "-",
            attribute["get"] or "-",
            attribute["set"] or "-",
            attribute["default"] or "-",
        ),
    ]
    if attribute["options"]:
        options = ", ".join(
            f"{key}={_clip(value, _OPTION_CLIP_CHARS)}"
            for key, value in attribute["options"].items()
        )
        lines.append(f"    options: {options}")
    return lines + _detail_lines(attribute)


def _item_lines(section: str, item: dict[str, Any], full: bool) -> list[str]:
    if section == "attributes":
        return _attribute_full(item) if full else [_attribute_short(item)]
    if section == "messages":
        lines = [_signature(item)]
    else:
        lines = [_port_line(item)]
    return lines + (_detail_lines(item) if full else [])


def _print_object(obj: dict[str, Any], section: str | None) -> None:
    print(
        f"{obj['name']}  module={obj['module'] or '-'}  category={obj['category'] or '-'}"
    )
    print(f"reference: {obj['page']}")
    for key in SECTIONS:
        if section is not None and section != key:
            continue
        items = obj[key]
        print(f"{key} ({len(items)})")
        for item in items:
            for line in _item_lines(key, item, full=section is not None):
                print(line)


def run_ref(
    object_name: str,
    refpages: Path | None,
    section: str | None,
    apps_root: Path = DEFAULT_APPS_ROOT,
) -> int:
    """Print reference data for one object. Returns 0, 1 (unknown), or 2 (error)."""
    root = resolve_refpages(refpages, apps_root)
    if root is None:
        if refpages is not None:
            where = f"--refpages {refpages}"
        else:
            where = f"searched {apps_root}; pass --refpages"
        print(f"error: no reference folder found ({where})", file=sys.stderr)
        return 2
    pages = _index(root)
    page = pages.get(object_name)
    if page is None:
        print(f"error: unknown object '{object_name}'", file=sys.stderr)
        near = difflib.get_close_matches(
            object_name, sorted(pages), n=_NEAR_MATCH_LIMIT, cutoff=0.6
        )
        if near:
            print("near matches: " + ", ".join(near), file=sys.stderr)
        return 1
    try:
        obj = load_object(page)
    except (ET.ParseError, ValueError, OSError) as exc:
        print(f"error: cannot read {page}: {exc}", file=sys.stderr)
        return 2
    _print_object(obj, section)
    return 0
