"""Linux/macOS partition of the pytest suite.

DEVTOOLS_TEST_SELECTION selects one side: ``linux`` runs every test not listed
in ``tests/macos-only.txt``, ``macos`` runs only the listed tests, and unset or
``all`` runs everything. Each listed entry is a pytest node id or a file/class
prefix followed by ``|`` and the reason the test needs macOS.
"""

from pathlib import Path

SELECTION_ENV = "DEVTOOLS_TEST_SELECTION"
SELECTIONS = ("all", "linux", "macos")
MACOS_ONLY_FILE = Path(__file__).with_name("macos-only.txt")


def read_selection(environ) -> str:
    value = environ.get(SELECTION_ENV, "").strip() or "all"
    if value not in SELECTIONS:
        raise ValueError(
            f"{SELECTION_ENV}={value!r} is not one of {', '.join(SELECTIONS)}"
        )
    return value


def load_macos_only(path: Path = MACOS_ONLY_FILE) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for number, raw in enumerate(
        Path(path).read_text(encoding="utf-8").splitlines(), 1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry, separator, reason = line.partition("|")
        entry, reason = entry.strip(), reason.strip()
        if not separator or not reason:
            raise ValueError(f"{path}:{number}: macOS-only entry needs '| reason'")
        if not entry.startswith("tests/"):
            raise ValueError(
                f"{path}:{number}: entry must start with 'tests/': {entry}"
            )
        if entry in seen:
            raise ValueError(f"{path}:{number}: duplicate entry: {entry}")
        seen.add(entry)
        entries.append((entry, reason))
    return entries


def matches(nodeid: str, entry: str) -> bool:
    return nodeid == entry or nodeid.startswith(entry + "::")


def find_stale_entries(entries, nodeids) -> list[str]:
    return [
        entry
        for entry, _reason in entries
        if not any(matches(nodeid, entry) for nodeid in nodeids)
    ]


def select_ids(nodeids, entries, selection: str) -> list[str]:
    if selection not in ("linux", "macos"):
        raise ValueError(f"select_ids needs 'linux' or 'macos', not {selection!r}")
    macos = {
        nodeid
        for nodeid in nodeids
        if any(matches(nodeid, entry) for entry, _reason in entries)
    }
    kept = [nodeid for nodeid in nodeids if (nodeid in macos) == (selection == "macos")]
    if not kept:
        raise ValueError(f"{SELECTION_ENV}={selection} selected zero tests")
    return kept
