# Native macOS Accessibility snapshots

`ax snapshot` reads a bounded Accessibility tree for one caller-selected PID.

Use it to inspect existing UI state when the target app is already open. It
does not discover or launch apps, issue AppleEvents, request Accessibility
permission, or invoke UI actions.

```sh
python3 -m codex_devtools ax snapshot --pid 84769 --window-title Settings \
  --max-elements 500 --max-depth 10
```

The PID is required and is echoed with the running process name and bundle ID.
The optional window filter is an exact title and must match one window. The
JSON contains the timestamp, every reported window title, and a breadth-first
tree for the selected window(s). Each tree record includes role, subrole, title,
description, identifier, help, scalar value, enabled state, `AXFocused` state,
depth and parent index where available. `focused: true` is the AX attribute read
on that tree node; for a uniquely selected exact mapper-window tree it exposes
which descendant Live reports as focused within that window. It is a passive
AX observation and does not establish that a keyboard event caused focus, that
the separate app-global `AXFocusedUIElement` belongs to the same window, or
that keyboard traversal is qualified. Unsupported/no-value/read errors remain
visible as a typed `focused_state` plus the raw `attribute_errors.focused` AX
code. A successful nil or AX no-value result is `absent`; unsupported is
`unsupported`; other read failures are `error`; malformed non-CFBoolean values
are `unknown_type` with error `-1`. Only CFBoolean values produce `focused:
true` or `false`; numeric 0/1 is not coerced. The top-level
`windows` inventory also includes each
window's `AXDocument` value when exposed, so a caller can bind an observation
to an exact open Set path. Missing or failed document reads are recorded and
must not be guessed from a window title. Attribute-specific AX errors are
recorded instead of silently treating failed reads as a control value. Strings are limited to 512
UTF-8 bytes; windows are capped at 64, element count defaults to 500 (hard
maximum 2048), and tree depth defaults to 10 (hard maximum 32). The
`bounds.windows_truncated` and `bounds.truncated` signal omitted windows or
reachable descendants. `bounds.children_unverified` separately marks child
enumeration that could not establish a fully known tree.
When an exact-title match falls outside the 64-window inventory, the command
refuses instead of returning a tree without the corresponding window metadata
and `AXDocument` pin.

For a passive mapper-local focus observation, the ordinary snapshot caller can
select the exact floating mapper window and read its bounded tree:

```sh
python3 -m codex_devtools ax snapshot --pid "$LIVE_PID" \
  --window-title "[tr1000_expression_editor]" --max-elements 2048 --max-depth 32
```

When an exact `--window-title` is provided, the snapshot also reports a
`focus_comparison` for that selected window. It reads the app's
`AXFocusedWindow`, `AXFocusedUIElement`, and, when that element is readable, its
`AXWindow` owner during the same helper invocation. Readable window handles are
compared directly to the selected window with Core Foundation `CFEqual`; the
relation is explicitly `equal` or `different`. Unreadable values carry typed
`state` values (`no_value`, `unsupported`, `error`, `success_nil`, or
`wrong_type`) and raw AX error codes when available. No window number, title,
or hash is used as an identity substitute.

Within the selected mapper tree, `focused: true` is the AXFocused descendant
reported for that node; inspect `attribute_errors.focused`, both truncation
flags, and `bounds.children_unverified` before interpreting missing results.
The cross-field observations are sequential, not atomic, and handles are not
serialized for cross-invocation identity. The focused element's owner being
equal to the selected window does not establish that the focused element is a
descendant in the returned tree or that any action is eligible. The snapshot
does not send a key or prove a traversal step. It remains read-only.

The versioned top-level shape is:

```json
{
  "format": "codex-devtools-ax-snapshot-v1",
  "status": "observed",
  "observed_at_utc": "...",
  "read_only": true,
  "permission": "Accessibility already trusted; no prompt requested",
  "target": {"pid": 1234, "process_name": "...", "bundle_identifier": "...", "launch_date": "..."},
  "bounds": {"max_elements": 500, "max_depth": 10, "max_windows": 64,
              "windows_observed": 1, "window_count": 1,
              "windows_truncated": false, "elements_observed": 1,
              "truncated": false, "children_unverified": false,
              "window_title_filter": "Settings"},
  "windows": [{"index": 0, "title": "Settings", "document": "file:///.../selected.als"}],
  "trees": [{"window_index": 0, "elements": [
    {"index": 0, "depth": 0, "role": "window", "title": "Settings",
     "description": "...", "value": false, "enabled": true,
     "focused": false, "focused_state": "false"}
  ]}],
  "focus_comparison": {
    "selected_window": {"index": 0, "title": "Settings"},
    "app_focused_window": {"state": "present", "relation_to_selected_window": "equal"},
    "app_focused_ui_element": {"state": "present"},
    "focused_ui_element_ax_window": {"state": "present", "relation_to_selected_window": "different"}
  }
}
```

`focus_comparison` is omitted unless an exact window title uniquely selects
one inventoried window. Its `selected_window.index` refers to the matching
`windows` entry, including that entry's `AXDocument` read state/value.

Optional AX attributes are omitted when unavailable. `focused_state` is always
present for a read of `AXFocused`, including `absent`, `unsupported`, `error`,
or `unknown_type`; exact AX errors appear under `attribute_errors`. Other AX
errors appear under `attribute_errors` or `children_error`; strings omitted from
the example can be truncated and are named in `truncated_attributes`. Element indexes are local to
the one snapshot, with parent references expressed as `parent_index`.
If the focused attribute is unavailable or unsupported, the node has no
`focused` boolean, its `focused_state` distinguishes the condition, and any AX
error code is preserved in `attribute_errors`.
Every element records `children_state`: `array` means an actual AXChildren array
was returned, `counted_empty` means AX returned `kAXErrorNoValue` and a separate
`AXUIElementGetAttributeValueCount` read succeeded with count zero, `no_value`
means AX returned `kAXErrorNoValue` without that proof, `error` means a
different AX read error, and `malformed` means success returned nil or a value
that could not be decoded as an AXUIElement array. The original AX error code is
retained under `children_error`; `-1` is a malformed-result sentinel, not an AX
error. When the count fallback is attempted, `children_count_error` records its
AX result and `children_count` records the count only on success. Only
`error` and `malformed` set legacy `bounds.truncated`; an unconfirmed
`no_value` preserves the existing `truncated` behavior but remains unverified
and sets `bounds.children_unverified`. A nonempty count, failed count read, or
negative count never proves a leaf. A nonempty array cut off at the depth limit
also sets both truncation and the strict unverified aggregate. Require both
`bounds.truncated == false` and `bounds.children_unverified == false` before
making any new complete-tree or focus-uniqueness claim. Older callers that only
check `truncated` keep their existing behavior; they do not thereby prove
strict tree completeness. For `AXFocused`, unknown/error and tree-unverified
states never count as false or as unique focus evidence.

The zero-count read is a separate, non-atomic observation. It establishes only
that the count API reported no AXChildren entries for that read; it does not
make the surrounding tree snapshot atomic. The command requires
`AXIsProcessTrusted()` to already be true. It never calls
the permission-prompting API. Each out-of-process AX message has a two-second
timeout, and the Swift process has a 30-second bound. It reads attributes only;
there is no AXPress, AXSetValue, keyboard/mouse input, preference write or
AppleEvent path in this tool.

AX values are current observations made during traversal, not a coherent atomic
snapshot. The timestamp marks report assembly and should not be mistaken for a
single instant across all controls. The PID must be checked against the
reported process identity to guard against stale PID reuse. Window titles and
control names can vary by Live version and locale. To verify one setting,
inspect its actual role, exact description/identifier, value and enabled state,
and take a fresh snapshot after any separately authorized change. A previous
JSON file or saved preferences file is historical evidence, not proof of the
running app's current state.

Finding a MIDI control in the tree does not by itself prove MIDI isolation or
wire behavior. The caller must positively identify the applicable port and
Track/Sync/Remote switches in the current snapshot; unknown or missing rows
remain unverified. The command intentionally does not interpret any AX row as
a MIDI pass/fail result.

Focused source checks:

```sh
.venv/bin/python -m pytest -q tests/test_ax_snapshot.py
swiftc -framework ApplicationServices -framework AppKit \
  codex_devtools/ax_snapshot.swift -o /tmp/codex-ax-snapshot
```

The Swift compile check does not query a running app. Native query results must
be collected by the coordinated desktop operator.

## Read-only saved-Set capture bundle

Run this command for a fresh identity and screenshot bundle of one saved Live 12 Beta Set.

```sh
python3 -m codex_devtools ax live-document-capture \
  --pid 1234 \
  --set "/absolute/path/to/Owned Set/Owned Set.als" \
  --out "/absolute/path/to/new-evidence-directory"
```

The command accepts fresh, read-only observations only. It requires an absolute existing `.als` path, a new output directory, and an exact Set window title matching the file stem. The observations must finish within 45 seconds. This is an acceptance bound, not a native action timeout. The command reads bounded AX snapshots before and after one visible-window PNG capture, inspects the exact Set transport without an action, and checks the saved file hash around the capture. The exact Beta app bundle, executable, PID, process launch generation, frontmost state, AX document/window identity and CG window ID/bounds must agree. Playback and recording flags must be stopped. The output contains `capture.png`, both AX and transport observations, the PNG capture receipt, and a `manifest.json` with SHA-256 and byte counts for each member. The raw capture receipt records its temporary staging path. The manifest binds the delivered PNG bytes and hash. Bounds in the manifest use screen points; PNG dimensions use pixels.

In the manifest, `window_id` is the CoreGraphics window number matched to a visible layer-0 window by PID and title, with each AX-frame component differing by less than one screen point. `ax_window_identity` is the AX CFHash for the selected window. `window_bounds_points` is the AX frame in screen points checked against the PNG receipt bounds. These are sequential observations. They cannot establish uninterrupted identity or state between samples.

This is observational evidence. It does not establish device placement, selection, editor association, visual content, occlusion, authorization to act, or host/runtime behavior. A matching screenshot hash only pins the captured bytes. The command does not click, activate, move, or resize windows.

The default saved-Set capture also has an explicit opt-in read-only Track
selection observation. It requests `AXSelected` from every serialized
`SessionView.Track[i].TitleBar` candidate and samples the full title-row and
`SessionView.Track[i].Mixer` ordinal inventories before and after the PNG
capture. The exact process generation and saved-Set SHA-256 are required. An
expected ordinal and title can be supplied together; omitting both records a
selection observation without claiming a target match:

```sh
python3 -m codex_devtools ax live-document-capture \
  --pid "$LIVE_PID" \
  --set "/absolute/path/to/Owned Set/Owned Set.als" \
  --out "/absolute/path/to/new-evidence-directory" \
  --expected-generation "$LIVE_GENERATION" \
  --expected-set-sha256 "$SET_SHA256" \
  --observe-track-selection \
  --expected-track-ordinal-one-based 25 \
  --expected-track-title "25-MIDI"
```

Only `track_selection_observation.status == "verified"` means both bounded
samples reported the same unique selected row and complete stable Track
inventory, and that row matched the requested ordinal and title. Without an
expected Track, a stable unique row is reported as `observed`. Missing,
ambiguous, unsupported, no-value, read-error, malformed, partial, changed,
inventory-changed, and mismatch outcomes remain explicit in the manifest and
the raw `ax-before.json`/`ax-after.json` members. Top-level `status: "captured"`
means the capture bundle was written; it never implies a Track was selected or
verified. AX state is sampled sequentially, not atomically. The option does
not select, click, focus, or otherwise act on a Track, and it does not establish
authorization or downstream action eligibility. It is unavailable in named
editor mode.

## Read-only named-editor observation

To observe one editor while independently pinning its saved Set, opt into editor
mode with the caller's current process generation, Set hash, Live version, and
Live build:

```sh
python3 -m codex_devtools ax live-document-capture \
  --pid 1234 \
  --set "/absolute/path/to/Owned Set/Owned Set.als" \
  --out "/absolute/path/to/new-editor-observation" \
  --editor-title "[Markov Transition Editor]" \
  --expected-generation 1797699072829422 \
  --expected-set-sha256 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef \
  --expected-live-version "12.4.25b4" --expected-live-build "12345"
```

Editor mode preserves the default Set-window command and receipt format when
`--editor-title` is absent. It passes the expected generation to the AX helper,
which checks the PID, exact Beta bundle and executable, and launch generation
before it reads windows. It requires one exact AX editor title, compares its
visible layer-0 CG window ID and bounds from the same metadata-enabled AX
snapshot, and verifies the Set's AXDocument in an independent app-wide snapshot.
It hashes the saved Set before and after sequential AX/CG metadata samples. By default, it does not save a PNG. It refuses missing or duplicate windows, modal AX
sheets/dialogs, stale or incomplete AX snapshots, process/Set drift, and
mismatched CG identity. The receipt reports visibility only; it does not
establish occlusion, focus, transport, input idleness, editor-to-track
association, or permission to act. It never activates or acts on the app.

Add `--editor-png` to this editor-mode command to include an exact-window PNG.
The option is valid only with `--editor-title`; without it, editor mode keeps
its existing receipt and files. The PNG capture occurs between the two exact
AX/CG editor observations, and the overall sequence remains bounded to 45
seconds. A visible background editor is permitted. The capture does not prove
foreground state, focus, occlusion, loaded-device identity, track association,
or control identity. The manifest retains the raw capture receipt (including
its temporary capture path) and separately pins the final `editor-window.png`
member by path, byte count, and SHA-256. The temporary path is removed when the
observation finishes. Screen Recording permission is only preflighted without a
prompt. PNG validation is limited to bounded, non-interlaced 8-bit RGB/RGBA
images. The command does not activate or act on the app.
