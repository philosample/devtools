# Environment check

Report the path and version of each local tool the DevTools checks need, read-only:

```sh
python3 -m codex_devtools env check
python3 -m codex_devtools env check --json
python3 -m codex_devtools env check --live-app "/Applications/Ableton Live 12 Beta.app" --search-path "$PATH"
```

| Component | Lookup | Requirement |
| --- | --- | --- |
| `node` | `node` on PATH, then the Ableton Live 12 Beta bundled Max Node (see [runtime discovery](RUNTIMES.md)) | `node --version` succeeds |
| `python` | `python3` on PATH | Python 3.10 or newer |
| `ruff` | `ruff-0.17.3` on PATH | reports exactly the pin in `codex_devtools/quality.py` |
| `ableton_live_12_beta` | `/Applications/Ableton Live 12 Beta.app`, or `--live-app` | bundle named `Ableton Live 12 Beta.app`, identifier `com.ableton.live`, version starting with `12`, executable `Contents/MacOS/Live` present and executable |

Exit status is 0 when every component is available. Otherwise it is 2, the
human output names each unavailable component on stderr, and the JSON output
lists them under `missing`. `--json` uses the same top-level `available` field
and per-component `path`, `version`, `provenance`, and `error` fields as
`runtime node --json`.

The command never launches Ableton Live or Max. It reads the Live version and
identifier from `Info.plist` only. Node, Python, and Ruff are each run with
`--version` under a five-second limit. Every path is resolved through symlinks
before any check, and a path that resolves inside any bundle or folder named
like an Ableton Live Suite edition is refused before it runs or is read. Node
never falls back to a Suite bundle, even when `--live-app` names one.

`--search-path` replaces PATH for the Node, Python, and Ruff lookups, so tests
can run against temporary folders.

Limits: this is a presence and version check of local tools. It does not prove
that Live loads a device, that a Node project works, that a MIDI route exists,
or that Ruff passes a given repository. Those require their own evidence. The
command installs nothing; use `python3 -m codex_devtools.quality bootstrap` to
install the pinned Ruff.
