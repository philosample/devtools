# TR Expression mapper gesture

The changed receipt schema is `codex-devtools-live-mapper-gesture-v2`. It
replaces v1 numeric mapper/focus identity fields with an exact mapper title,
typed optional window number, focused-owner evidence, process-generation pin,
and same-invocation `mapper_preserved_cf_equal`. Consumers must reject v1 for
this caller; v1 receipts are not silently interpreted using v2 fields.

This paired caller is for the private row 3 keyboard case. Its current source
pins are Set SHA-256
`56eadba63a7ba3a2c5ea62555334d2ca49b6f1fb6fea30afbf13c04291b27096`, device
source `4fad5b6e16405ce4cb59c147d0ac839b9f54f1a2`, manifest SHA-256
`a8dd323dd2d027d8b09d5d900512326c5c6ac00dbc1c037d13515017af32e5b4`, and
AMXD SHA-256
`362376ac620af290a7115b38821e3751485be7fd0c9e7758f1f548aae6394fa1`.
Use the exact private Set named in the product case handoff and verify its hash
before reserving Live.

The launcher identifies the exact `com.ableton.live` PID and `AXDocument` URL,
then resolves one enabled `AXCheckBox` with description
`tr1000_expression_open_editor`. Its ancestry must include the exact first
device group identifier `TrackView.Device[0]` and title from the selected
fixture. The implementation does not target an `Edit` button or use Max's
authoring process. The read-only preflight is the default:

```sh
python3 -m codex_devtools ax live-mapper \
  --pid "$LIVE_PID" \
  --set "/path/to/row3_v8ui_internal_tab_probe.als" \
  --set-sha256 "$EXPECTED_SET_SHA256" \
  --device-title "TR-1000 Expression Row3 V8UI Tab Probe"
```

Review the target and Set identity in the JSON receipt. To launch the mapper,
repeat the same command with `--execute`. The helper takes a fresh AX read,
revalidates the exact PID generation, Set bytes, and named control in the same
process that dispatches, then makes one `AXPress`. It returns the exact title
of the one new Live window and reports `AXWindowNumber` as optional typed
metadata. The before/after window set is compared with `CFEqual`; window number
and `CFHash` are not identity decisions. If the
press has an uncertain result, inspect Live before retrying.

The launcher traverses the complete Set ancestry before identifying the
checkbox. `AXChildren` returning `kAXErrorNoValue` is treated as an empty leaf
only when a separate `AXUIElementGetAttributeValueCount` call succeeds and
reports zero. A positive or negative count, or any count-read error, leaves the
ancestry unverified and refuses the launch before `AXPress`. The separate read
is not atomic with the original read; existing exact Set and process-generation
checks still apply.

Save and inspect the successful launch JSON receipt. The Tab CLI can take that
receipt directly so the Set URL/hash, Live PID/generation, and exact mapper
title are carried without retyping. Save the launch command's JSON stdout to a
local receipt file and inspect its successful `launched` result before reuse:

```sh
python3 -m codex_devtools ax live-mapper-tab \
  --set "/path/to/row3_v8ui_internal_tab_probe.als" \
  --launcher-receipt "/path/to/mapper-launch-receipt.json"
```

The selected local Set path must resolve to the exact URL in the receipt and
match its SHA-256. The receipt must be a successful v2 `launched` result; an
uncertain launch or legacy schema is refused. Existing manual pin arguments
remain available, and when supplied with a receipt all four values must match
it. The receipt is an unauthenticated pin handoff, not an authorization token:
`--execute` is still explicit and the helper freshly revalidates the Live process
generation, Set bytes/document, exact mapper, and mapper-local focus before
posting a key. AX handles are not serialized between helper invocations, so
this does not claim cross-invocation handle continuity. The Tab command
defaults to no dispatch:

```sh
python3 -m codex_devtools ax live-mapper-tab \
  --pid "$LIVE_PID" \
  --set "/path/to/row3_v8ui_internal_tab_probe.als" \
  --set-sha256 "$EXPECTED_SET_SHA256" \
  --mapper-window-title "[tr1000_expression_editor]" \
  --process-launch-date "$LIVE_LAUNCH_DATE"
```

After reviewing the preflight, append `--execute` once. The helper requires the
focused window to be `CFEqual` to the unique exact-title mapper and requires the
current `AXFocusedUIElement`'s `AXWindow` owner to be `CFEqual` to that mapper.
Missing or unreadable owner evidence refuses before either Tab key event is
posted; an owner that resolves to the Set also refuses. It records the underlying
Set's one `SessionView` or `ArrangementView` group ID, posts one Tab down/up to
the same Live PID, and reads the mapper focus and main-view group again. It
never activates Live, raises the Set window, or clicks another window. The
receipt reports `view_switched`, `focus_preserved`, and `mapper_preserved`.
Any unknown post-action observation is a stop condition; do not repeat the Tab
without inspecting Live.

Archived native AX evidence exists for the Set/device/control side of this
resolver: `live-after-console-close.ax.json` records the exact Set window
`row3_v8ui_internal_tab_probe`, `TrackView.Device[0]` titled `TR-1000
Expression Row3 V8UI Tab Probe`, and its enabled `AXCheckBox` child described
as `tr1000_expression_open_editor` (evidence folder
`/Users/philosample/workstation-docs/evidence/row3-v8ui-tab-private-probe-native-01a23d75/`).
The same snapshot has one `SessionView` AXGroup in that Set tree. It does not
contain an `ArrangementView` group or a mapper window. Another archived process
inspection records a window number for a `TR-1000` source window, but that
value is not tied to the mapper or shown as an `AXWindowNumber` attribute in
the AX snapshot. Mapper `AXWindowNumber` is now optional and is not used for
identity. The paired `SessionView`/`ArrangementView` observation remains an
unqualified native assumption. The source/fixture handoff is not a qualified
observed native path; the operator's read-only preflight must verify those
fields and their values before any dispatch. Current native topology also
showed the app-focused element owned by the Set while the mapper was the
focused window; this source revision deliberately refuses Tab until mapper-
local focus is proven.

The offline regressions reject a wrong document, Max authoring process, wrong
role, disabled control, wrong device ancestry, duplicate control description,
Set-owned or unreadable mapper focus, and Live process-generation drift. They
also check the helper's unique complete-window and CFEqual gates. Pair tests
distinguish a Session-to-Arrangement switch while mapper-local focus remains
proven. They do not prove that Live's AX tree exposes those controls as
expected, that the native Tab was accepted, or that any hardware received MIDI.
A product operator must run the native case and attach the resulting launch
and Tab receipts and the required before/after mapper evidence to the row 3
case.

Focused offline checks from the DevTools checkout:

```sh
python3 -m unittest tests.test_live_mapper_gesture tests.test_ax_snapshot -v
swiftc -framework ApplicationServices -framework AppKit -framework CoreGraphics \
  codex_devtools/live_mapper_gesture.swift -o /tmp/live-mapper-gesture-check
swiftc -framework ApplicationServices -framework AppKit \
  codex_devtools/ax_snapshot.swift -o /tmp/ax-snapshot-check
```
