# Codex DevTools

Command-line tools for inspecting Max and Ableton Live artifacts, assembling offline
Max for Live candidates, and collecting reproducible test evidence. The Python CLI
uses the standard library and runs directly from a checkout.

## Quick start

From the repository root on macOS, with Python 3.14:

```sh
python3 -m codex_devtools --help
python3 -m codex_devtools max inspect path/to/device.amxd --json
python3 -m codex_devtools ableton inspect-set-device-refs path/to/selected.als
python3 -m codex_devtools hash manifest path/to/source --out /tmp/source-hashes.json
```

From another project, point `PYTHONPATH` at your checkout and keep the current
directory as the working directory:

```sh
DEVTOOLS_CHECKOUT=/path/to/devtools
PYTHONPATH="$DEVTOOLS_CHECKOUT${PYTHONPATH:+:$PYTHONPATH}" python3 -m codex_devtools --help
```

Inspection, static validation, hashing, and offline packaging run without Live or
Max. Native Accessibility and CoreMIDI commands require macOS and the prerequisites
in their runbooks. Commands that write artifacts, control apps, send MIDI, or merge
pull requests have dedicated arguments and validation described below.

The row 3 TR Expression launcher and paired Tab observer are documented in
[`docs/LIVE-MAPPER-GESTURE.md`](docs/LIVE-MAPPER-GESTURE.md). The launcher
defaults to a read-only preflight; `--execute` performs one AXPress only after
the exact Live Set path and SHA-256, first-device ancestry, enabled checkbox
role and unique description match. The native helper rechecks the Set bytes
before acting. Its receipt supplies the floating mapper identity for the
paired observer. That command also defaults to preflight; `--execute` posts one
Tab to the same Live PID while reading, without activating, the mapper focus and
underlying Session/Arrangement view before and after. These commands need a
coordinated native operator and are not an offline or hardware acceptance.

Capture one exact visible window to a new file without activating or changing the
application. The command requires the owning PID and exact OS window title, checks
Screen Recording permission without prompting, and returns a JSON receipt with
the OS owner, window identity, PNG hash, and dimensions:

```sh
python3 -m codex_devtools window capture --pid 1234 \
  --window-title "Expression Editor" --out /private/tmp/expression-editor.png
```

## Command reference

| Area | Entry points and documentation |
| --- | --- |
| Max files | `max inspect`, `max extract`, `max validate`, `max query`, `max amxd-check`, `max preview`, `max ref`, `max package-m4l-candidate`. See [read-only queries](#read-only-max-queries), [installed reference pages](#max-reference-pages), and [archive and graph behavior](#archive-and-graph-behavior), [inline inputs](docs/MAX-INLINE-INPUTS.md), [read-only AMXD check](docs/MAX-AMXD-CHECK.md), [static preview](docs/MAX-PREVIEW.md), and [offline candidate packaging](docs/M4L-PACKAGING.md). |
| Ableton Sets | `ableton inspect-set-device-refs` and `ableton copy-with-device-ref` inspect or explicitly retarget selected references in an owned sibling copy. See [Set references and copy modes](docs/ABLETON-SET-DEVICE-REFS.md). |
| Live on macOS | `ax` covers [snapshots](docs/AX-SNAPSHOT.md), [settings navigation](docs/LIVE-SETTINGS-TAB.md), [MIDI inputs](docs/LIVE-MIDI-INPUTS-CONTROL.md), [MIDI Output Sync and explicitly approved paired historical restore](docs/LIVE-MIDI-SYNC-CONTROL.md), [capture switch verification](docs/STUDIO-CAPTURE-AX.md), [transport and focus](docs/LIVE-TRANSPORT-CONTROL.md), [Set open](docs/LIVE-SET-OPEN.md), [Save As](docs/LIVE-SET-SAVE-AS.md), and [Set lifecycle](docs/LIVE-SET-LIFECYCLE.md). Native CUA sessions can also use the [standalone Save As helper](docs/CUA-LIVE-SAVE-AS.md). |
| Window evidence | `window capture` saves a PNG for one exact PID-owned, visible window title. See [exact-window PNG capture](docs/WINDOW-CAPTURE.md). |
| Waiting | `wait process`, `wait file`, and `wait port` wait once, with a required deadline, for a pinned process to start or end, a file to exist (optionally as strict JSON), or `127.0.0.1` to accept a connection. Observation only. See [bounded waits](docs/WAIT.md). |
| MIDI and harnesses | `midi` covers [capture, loopback, export, and assertions](docs/MIDI-CAPTURE.md). `harness` controls [opt-in test-harness mailboxes](docs/HARNESS-CONTROL.md) that expose an existing test driver. |
| Source and deployment | `hash manifest` records sorted relative paths, byte counts, and SHA-256 hashes. It excludes Git metadata, symlinks, virtual environments named `.venv` or `venv`, common caches, `.DS_Store`, `outputs`, `work`, and its own destination. `deploy` provides [per-file plan, apply, verify, and rollback](docs/DEPLOYMENT.md). |
| Runtime and contribution | `runtime node` [finds an existing Node.js runtime](docs/RUNTIMES.md). `env check` [reports Node, Python, pinned Ruff, and Live 12 Beta paths and versions](docs/ENV-CHECK.md). See [Python quality and test setup](docs/QUALITY.md), [worktree ownership](#worktree-ownership), and [PR readiness and guarded merge](docs/PR-READINESS.md). |
| Test runs | `test run -- CMD ARGS...` runs one pytest, unittest, TAP, or `node --test` command and prints only a verified summary. See [quiet test runs](#quiet-test-runs). |
| Workstation access | The [standalone RustDesk scripts](docs/RUSTDESK.md) cover macOS client setup and optional self-hosting. Their setup and service commands change local configuration when invoked. |

### Archive and graph behavior

`max inspect` reports file and entry hashes, wrapper status, and graph counts
where the root payload is Max JSON. The reader recognizes the observed
`mx@c` archives and `ampf` wrappers with `aaaa`, `iiii`, or `mmmm` tags.
It rejects unknown wrapper variants, encrypted payloads, and invalid archive
bounds. `max extract` preserves exact entry bytes and refuses unsafe,
duplicate, or existing output paths. `max validate` checks JSON graph
structure and port references. Native object behavior, loading, and MIDI
require separate evidence.

### Max reference pages

`max ref OBJECT` reads installed `*.maxref.xml` pages from the `max-ref` and
`m4l-ref` folders. It prints the object's inlets, outlets, messages, and
attributes, with each attribute's type and default. Descriptions are not
printed by default. The command writes no files and launches nothing.

- `--refpages PATH` names a refpages folder that contains `max-ref` or
  `m4l-ref`. Without it, the search covers `/Applications/*.app`: standalone
  `Max.app` comes first, then `Ableton Live 12 Beta.app`, then other `.app`
  bundles in name order. Each is checked at its bundled
  `C74/docs/refpages` path. An explicit path is never replaced by a search.
- `--section {inlets,outlets,messages,attributes}` prints one section in full,
  with digests and descriptions clipped to 240 characters.
- Exit codes: 0 for a found object, 1 for an unknown name (near matches go to
  stderr), and 2 for no reference folder or an unreadable page.

### Read-only Max queries

`max query FILE` reads a `.maxpat`, `.amxd`, or MXF file and never writes.
Each result is one line with its patcher path (`root`, or `root/<label>` for an
inline subpatcher), id, class, text, and scripting name:

- `--class NAME`, `--name REGEX`, `--text REGEX` filter objects; `--name` also
  matches Live parameter long and short names.
- `--path PATCHER` (`root` or `root/p sub`) limits `--cords`, object listings,
  and `--params` to one patcher. It is rejected with `--diff`.
- `--cords ID_OR_NAME` lists cords into and out of one object. If the id or name
  matches more than one object, it prints a `--path` command for each candidate
  and exits 2. When two candidates share a patcher, the command uses the id.
- `--params` lists Live parameters in Parameter Order (ties keep file order):
  type, range or choices, initial value, and the raw unit-style integer.
- `--diff OTHER` compares two files with the same patcher walk. Every key is
  compared by default: box keys and saved attributes (including `valueof`
  entries beside `parameter_*`), cord keys and attributes, every patcher's own
  keys (root and subpatchers), top-level JSON keys outside `patcher`, added or
  removed patchers, and duplicate or id-less boxes (matched by occurrence).
  Live parameters are reported as `param` lines with every `parameter_*` key.
  For `.amxd` and MXF archives, dependencies are compared by name and SHA-256;
  the wrapper device tag and meta value are compared too.
- Position keys are ignored unless `--layout` is given: `patching_rect`,
  `presentation_rect`, and the patcher window `rect`. Cord midpoints are
  compared as content.
- Box order is drawing order, so a reordered list is reported as
  `~ patcher PATH: box order changed` for each patcher (root and subpatchers)
  whose boxes present in both files appear in a different sequence. Adding or
  removing a box alone is not an order change, and `--layout` does not change
  this check. Patching positions can decide message order when one outlet feeds
  several objects, and a panel can cover controls, so "same except layout" is
  not proof of the same behaviour.
- `--json` emits the results with `count` and `more`; `--limit N` (default 100)
  prints an `N more` line when results are cut.

`--diff` prints `same` only when the file bytes are equal. Other no-difference
results are qualified: `same except layout (N)` (N objects or patchers moved,
exit 0), or `same content; file bytes differ (dependencies compared: ...)`.
The second form does not compare archive directory and padding bytes, JSON
whitespace, or key order.

Exit codes: 0 matches (or a `same` line for `--diff`), 1 no match (or differences for
`--diff`), 2 unreadable file, invalid regex, ambiguous `--cords`, or incompatible
options. These are saved-graph facts only, not Max or Live behavior.

### Worktree ownership

`worktree start --repository /path/to/repo` creates and registers a named worktree
with an explicit owner chat, story, and plan. See `worktree start --help` for
required arguments. `register` records an existing branch worktree, `update`
refreshes its head and plan or PR, and `audit` reads the registry and flags
missing or changed worktrees. The default registry is
`${XDG_STATE_HOME:-~/.local/state}/codex-devtools/worktrees.json`.
`CODEX_DEVTOOLS_WORKTREE_REGISTRY` overrides it for testing.

`register` and `update` accept a positive PR number or a same-repository HTTPS
GitHub pull URL for `origin`. The owner runs `release` when work is complete.
`finish --pr N` runs `update`, `release` and `cleanup` in one step; every guard
runs before anything is written, so a refusal leaves the registry unchanged.
`cleanup` requires explicit release, a GitHub-verified merge at the exact
recorded PR head, and no changes except ignored cache entries (`__pycache__`,
`.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `.DS_Store`, `*.pyc`). Cache
symlinks and caches containing symlinks still refuse; cache entries are deleted
without following links before a normal `git worktree remove`.
`finish --pr N` is the normal end of a worktree after its PR merges: it records
the PR, releases ownership and removes the worktree when every guard passes.
If a guard refuses, the worktree stays registered and nothing is written.

A coordinator cleans up an ended session's worktrees with the owner sweep:
`worktree sweep --owner OWNER` (dry run), then `--apply --approved FILE` with
the entries you approve (see below). `--owner` and
`--worktree PATH` are repeatable; when either is given they restrict candidates
to registered worktrees of those owners and/or paths (both must match if both
are given), and `--idle-days` defaults to 0. All other guards still apply: open
files, lock, dirty state, merged-head match and default branch. Without them the
default stays `--idle-days 3`.

`start` prints one line on stderr (stdout stays JSON) when the owner has merged
worktrees that a sweep would remove:
`N merged worktrees of this owner are not removed; review them with: python3 -m codex_devtools worktree sweep --owner OWNER`.
It runs one `gh pr list` per repository with a 5-second timeout. If `gh` is
missing, slow or fails, nothing is printed and `start` still succeeds.

`sweep` is a dry run unless `--apply` is given. It scans only the repositories
that have registry entries, including their linked worktrees that are not
registered; unregistered worktrees have empty owner and PR fields in their
records. It removes only worktrees that are not the main checkout, unlocked, not
detached, not on the repository's default branch, clean apart from caches, idle
for at least `--idle-days` (default 3) by the newest file mtime or HEAD reflog
mtime (the git index is ignored), with no open files (`lsof`), not a symlink
target from another worktree, and whose HEAD is the head of a merged GitHub PR.
Merged PR heads (up to 20000 per repository), symlink targets and the default
branch are read once per run. Before each removal the live checks (worktree
list, mtime, git status and cache plan, open files, HEAD and branch) run again,
and a restore record (repository, path, branch, head, owner, PR) is first
appended to `worktree-restore-records.json` beside the registry. After a worktree is
removed, its local branch is deleted with `git update-ref -d` against the merged
head, so git refuses if the branch moved. A branch is kept, and reported under
`branches_not_deleted`, if it is the default branch or is checked out in another
worktree, or if the delete is refused. Deleted branches are reported under
`branches_deleted`. Issue and PR records carry execution status.

`prune` drops registry entries whose directory no longer exists and which the
repository's `git worktree list` no longer names (run `git worktree prune` in the
repository to clear git's own record first). It is a dry run unless `--apply` is
given, never touches branches or files, and keeps an entry whose repository is
missing or whose git query fails.

`sweep --apply` also requires `--approved FILE`; without it nothing is removed and
the command exits 2. The file is a JSON list with one object per approved worktree,
each with exactly the keys `worktree` (absolute path), `branch` and `head`:

```json
[{"worktree": "/abs/path/to/worktree", "branch": "codex/name", "head": "40-hex-commit"}]
```

Its entries are the dry run's `removable.entries`, so a reviewed copy is the simplest
source (for example `sweep --owner OWNER > dry.json`, then keep only the approved
objects of `.removable.entries` in the file). Duplicate paths, other keys, missing
keys, blank values or a relative path make the whole file an error. With `--apply`,
only a candidate listed with its current branch and head is removed. Candidates not
in the list, listed entries whose branch or head changed, and listed entries that are
no longer candidates or do not exist are kept and reported under `approval`
(`not_in_list`, `head_or_branch_changed`, `not_candidate`). The list never overrides
the other guards. A dry run validates `--approved` if it is given and ignores it.

### Quiet test runs

`test run [--timeout S] [--lines N] -- CMD ARGS...` runs the command without a
shell, in its own process group. It prints the result, framework, counts,
exit status, duration, the first N failing test names (default 20, then
`and N more`), and the path of the full log in a temporary directory. The
timeout defaults to 600 seconds. Options go before `--`.

Exit 0 requires a recognised unittest, pytest, TAP, or `node --test` summary
with at least one passing test and command exit 0. Exit 1 covers failures,
no tests, all tests skipped, or a non-zero exit with no failing test. Exit 2
covers unrecognised or ambiguous output (the last N log lines are printed), a
timeout, or SIGINT/SIGTERM; those stop the whole process group.

### PR state summary

`pr state N [N...] [-R owner/name] [--json]` prints one read-only line per pull
request: state (`open`, `draft`, `merged`, `closed`), a 12-character head,
mergeability, check counts (`pass`, `fail`, `pending`, `other`) with failing
check names, and the number of unresolved review threads across all pages.
With no checks it prints `checks: no checks`. If any read for a PR is
incomplete, that PR prints `#N error: ...` and the command exits 2; failing
checks or unresolved threads do not change the exit code. `-R` defaults to the
current repository. The command never writes to GitHub.

## Development checks

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pytest -q
node tests/live_set_save_as.test.mjs
bash -n scripts/rustdesk-all-in-one-macos.sh
bash -n scripts/rustdesk-client-macos.sh
```

Create this environment once, in the main checkout (not a linked worktree).
Worktrees reuse it: pre-push runs `scripts/find-test-python.sh`, which tries the
main checkout's `.venv` and then the pipx pytest venv.

Pytest includes offline regressions, subprocess and mailbox tests, and several
macOS Swift compile checks. The Node Save As tests use a fake app. For hook
setup and CI coverage, see [Python quality tooling](docs/QUALITY.md).

CI splits pytest between two jobs in [regression.yml](.github/workflows/regression.yml).
The Linux job runs every test except the ids in `tests/macos-only.txt`; the
macOS job (`Offline regression (macOS)`) runs only those. Each entry is a node
id, class, or file, then `|` and the reason it needs macOS. A test belongs there
only if it cannot pass, or would silently skip, on Linux. Set
`DEVTOOLS_TEST_SELECTION=linux` or `macos` to run one side locally; unset runs
everything. `tests/test_macos_partition.py` fails if the two sides overlap or
miss a test, if an entry is stale or has no reason, or if a side selects zero
tests.

Project-specific device mappings, runtime fixtures and musical acceptance
records live with their projects. The [promotion review](docs/PROMOTION-REVIEW.md)
records reusable mechanics, and [guidance snapshots](guidance/README.md) document
their intended development use. Keep user Sets, commercial assets, credentials,
installation paths, and local receipts outside the source tree.

## Guarded one-shot AMXD placement

`ax live-amxd-placement prepare` observes one already-staged AMXD in an
operator-owned Finder window and one selected, empty Live Device Detail. It
never activates or changes either app. Supply exact Beta PID and generation,
saved Set path/hash, AMXD path/hash, Finder PID/window, track ordinal/title/count,
and a SHA-pinned JSON inventory mapping every direct regular package filename
(including the AMXD) to its SHA-256. The inventory must contain no duplicate,
alias, hidden, linked, nested, missing, or extra entries.

```sh
python3 -m codex_devtools ax live-amxd-placement prepare \
  --live-pid 42431 --live-generation-us 1797765217701236 \
  --set /path/to/owned.als --set-sha256 SET_SHA256 \
  --artifact /path/to/staged/Device.amxd --artifact-sha256 AMXD_SHA256 \
  --inventory /path/to/package-inventory.json --inventory-sha256 INVENTORY_SHA256 \
  --finder-pid 733 --finder-window-id 7797 \
  --track-ordinal 32 --track-title 32-MIDI --track-count 35 --out /private/tmp/place-run
```

Review both fresh no-shadow PNGs in the private run directory. In the Live
image, verify the highlighted target strip/title/ordinal and footer agree with
the pinned target and that Device Detail is visibly empty. In Finder, verify the
selected AMXD icon and complete filename. AXSelected is unavailable and is not
used. If AX omits a standalone icon element, visual review of the captured icon
and filename is essential; the source-row rectangle includes the icon and the
space through the label cell, and its entire bounds must fit the scroll viewport,
window, and visible display with margin. Review takes place under the same
operator lease and foreground. Do not use keyboard or desktop input. Require at
least 120 seconds of prior idle; complete dispatch within 90 seconds of prepare.
The separate terminal process must already have Automation permission for
Finder; this command does not activate an app or request a permission prompt.
Finder process identity uses the closed source literal
`sysctl-kern-proc-pid-starttime-v1` and the exact `KERN_PROC_PID` process-start
record, even when `NSRunningApplication.launchDate` is available. Unsupported
or older untagged v1 prepared receipts refuse before dispatch; Finder start
identity never replaces Live Beta's separate launch-generation pin.

```sh
python3 -m codex_devtools ax live-amxd-placement dispatch \
  --run /private/tmp/place-run --prepared-digest PREPARED_JSON_SHA256 \
  --confirm --review-target-footer --review-source-label-icon
```

If the current arm control is hidden, prepare with `--arm-evidence PATH` and
`--arm-evidence-sha256 SHA256` using independently captured exact-target
arm-off evidence, then add `--review-arm-history` at dispatch after reviewing
it. Historical evidence never proves current state. Dispatch rechecks process,
Set/package bytes, exact source/target, route, stopped transport, 44.1 kHz,
empty AX subtree, foreground/idle, geometry, and pixels immediately before one
fixed drag. A pixel difference, including animation, conservatively refuses.
The durable result is `posted`, `unknown`, or `refused`; never retry a run with
`unknown`. Verify device presence with a separate fresh passive capture. Neither
dispatch nor readback proves which AMXD bytes Live loaded, MIDI output, or
hardware behavior.
