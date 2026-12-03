# Live MIDI Output Sync control

`ax live-midi-sync` inspects one exact Live process and its complete, bounded
Settings tree. It matches only enabled `AXCheckBox` controls whose descriptions
end in `: MIDI Output: Sync`. The caller supplies the expected app bundle ID and
the independently observed number of output rows; missing, extra, duplicate,
renamed, disabled, unreadable, or truncated rows stop the operation.
An auxiliary window with a readable empty title can coexist with Settings.
An unreadable window title still stops the inspection.

Inspect is the default and never changes Live:

```sh
python3 -m codex_devtools ax live-midi-sync \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 21 \
  --out /private/tmp/live-midi-sync-baseline.json
```

New baselines use v2 and record the exact PID, bundle and process launch time,
the unique Settings window identity, complete snapshot bounds, observation time,
sorted output Sync rows, and the complete ordered Settings checkbox inventory.
They are point-in-time records and must be no older than five minutes for
ordinary actions. Legacy v1 baselines remain valid for ordinary isolate/restore
within the same age limit; they cannot authorize historical restore because
they do not contain the complete checkbox state. A caller may use
`--max-baseline-age-seconds` to choose a shorter interval.

Actions require explicit `--execute`, the original caller-supplied baseline,
the same independently supplied expected count, and a new receipt path:

```sh
python3 -m codex_devtools ax live-midi-sync \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 21 \
  --execute --action isolate --baseline /private/tmp/live-midi-sync-baseline.json \
  --receipt /private/tmp/live-midi-sync-isolate.json

python3 -m codex_devtools ax live-midi-sync \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 21 \
  --execute --action restore --baseline /private/tmp/live-midi-sync-baseline.json \
  --receipt /private/tmp/live-midi-sync-restore.json
```

When a foreground/focus guard refuses before or between presses, the stopped
receipt may include an optional `focus_diagnostics` object. It records the
target process `isActive` result, the observed frontmost PID, and the focused
AX window's role, title, and exact match against the selected Settings window.
Each fact is tagged `observed`, `unavailable`, or `error`; missing AX values,
unsupported attributes, and AX error codes stay explicit. The diagnostic is
bounded to the focused window and these facts; it does not include the Settings
tree or checkbox values.

These are separate read-only observations captured immediately after refusal,
not an atomic snapshot or a claim about which value caused an earlier focus
change. They do not relax any guard, retry, activate Live, press a control, or
change `manual_inspection_required` semantics. A receipt without this optional
object remains valid under the existing v1 receipt contract.

Immediately before each press, the native helper re-enumerates the complete
bounded Settings tree and requires the same Settings window and output controls,
with every name, description, enabled checkbox state, AX element identity, and
current value still matching. It uses the freshly observed target element for
that press. The helper also rechecks the caller-selected baseline age limit
(default five minutes) before every press, so time spent starting the helper or
completing earlier actions cannot make a stale baseline authorize a later one.
It isolates only baseline-on rows, pressing each once and reading it back.
Restore requires every current row to be either its original value or a
partially isolated zero; it restores only original-on rows and never changes
original-off rows. The target Live process and Settings window must remain the
frontmost/focused target. Any unexpected state or uncertain press stops further
actions. Receipts are new files, never overwritten. A stopped receipt marked
`manual_inspection_required` must be inspected before another action; there is
no retry loop.

For an expired original v2 baseline, first restore MIDI input Track, Sync and
Remote Control settings while Output Sync remains isolated. The input baseline
for this step must have been captured while Output Sync was already off. Capture
a fresh complete input inventory and restore it against that original input
baseline; then capture a new complete `live-midi-sync` inventory and use it
only as the current-state evidence for restoring the original output baseline:

```sh
python3 -m codex_devtools ax live-midi-inputs \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 8 \
  --out /private/tmp/live-midi-inputs-current.json

python3 -m codex_devtools ax live-midi-inputs \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 8 \
  --execute --action restore --baseline /private/tmp/live-midi-inputs-original.json \
  --historical-current-inventory /private/tmp/live-midi-inputs-current.json \
  --receipt /private/tmp/live-midi-inputs-restore.json

python3 -m codex_devtools ax live-midi-sync \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 21 \
  --out /private/tmp/live-midi-sync-current-v2.json

python3 -m codex_devtools ax live-midi-sync \
  --pid 58198 --expected-bundle-id com.ableton.live --expected-count 21 \
  --execute --action restore --baseline /private/tmp/live-midi-sync-original-v2.json \
  --historical-current-inventory /private/tmp/live-midi-sync-current-v2.json \
  --receipt /private/tmp/live-midi-sync-restore.json
```

The original file is never edited or retimestamped. Historical restore accepts
only v2 original and current inventories; current evidence must be no older
than five minutes and must match the original PID, bundle, process launch time,
Settings window identity, complete snapshot bounds, and ordered checkbox
identity set. All non-output-Sync checkbox values must still equal their
original values. An originally-on Output Sync checkbox may be either zero or
one, allowing recovery after a partial isolation; an originally-off checkbox
must remain zero. The same checks and current-inventory hash are repeated by the
native helper immediately before each press. Historical evidence is restore
only; ordinary isolate and restore keep their original five-minute baseline
freshness rule.

## Paired historical input Track and output Sync restore

`ax live-midi-combined-restore` is an opt-in recovery path for a saved original
input inventory and output Sync inventory when Settings has been recreated in
the same Live process. It rebinds controls by a unique exact description after
requiring matching process generation, complete checkbox descriptions, roles,
enabled states, traversal indices, bounds, and independent input/output counts.
Pass `--approve-description` once for each exact originally-On input Track or
output Sync description authorized in this transaction. It is required for
preview and execute. An originally-On flag within those same families remains
protected unless its description is approved. Approved flags may have either
value in the current inventory, allowing a partial restore; every unapproved
flag and all other checkboxes must retain their original values. Preview is
offline and read-only:

```sh
python3 -m codex_devtools ax live-midi-combined-restore \
  --pid PID --expected-bundle-id com.ableton.live \
  --expected-input-count INPUT_ROWS --expected-output-count OUTPUT_ROWS \
  --approve-description 'DEVICE: MIDI Input: Track' \
  --approve-description 'PORT: MIDI Output: Sync' \
  --input-baseline /private/tmp/live-inputs-original.json \
  --sync-baseline /private/tmp/live-sync-original-v2.json \
  --current-inventory /private/tmp/live-sync-current-v2.json
```

The preview lists only approved original-On flags currently Off, paired with
the fresh AX identities observed in the current file. A Settings identity and
checkbox identity set may have changed; the descriptions, traversal indices,
roles, enabled states, all other values, exact process generation, and full
bounded tree must still match. The original files remain immutable.

To apply the previewed restore, keep Settings foreground and pass a new receipt
path with explicit `--execute`:

```sh
python3 -m codex_devtools ax live-midi-combined-restore \
  --pid PID --expected-bundle-id com.ableton.live \
  --expected-input-count INPUT_ROWS --expected-output-count OUTPUT_ROWS \
  --approve-description 'DEVICE: MIDI Input: Track' \
  --approve-description 'PORT: MIDI Output: Sync' \
  --input-baseline /private/tmp/live-inputs-original.json \
  --sync-baseline /private/tmp/live-sync-original-v2.json \
  --current-inventory /private/tmp/live-sync-current-v2.json \
  --execute --receipt /private/tmp/live-midi-combined-restore.json
```

Execution first compares a live complete inventory to the supplied fresh
current file. It then reobserves the complete state before every single action,
rebinding to the fresh exact description and identity. The existing input or
output native guard receives a matching per-action baseline and complete
current inventory, checks focus/process/freshness and all checkbox values
again immediately before the press, then reads the full tree back. The wrapper
also verifies the complete one-action delta before continuing and exact final
state equality. Any drift or uncertain press stops the transaction. The
exclusive receipt records known, unknown and not-attempted actions and requires
manual inspection after an attempted stop. There is no resume or automatic
replay. Total application window count and Settings window index may change;
the bounded Settings tree limits, element count, checkbox count, descriptions,
roles, enabled states and traversal indices remain exact. This new path has
offline CLI-double coverage. Separately, a verified Live Beta trial completed
seven approved settings actions: three input Track and four output Sync flags.
A fresh full inventory then matched all 122 controls. This evidence applies
only to preference restoration and readback in that Live process; it does not
establish MIDI wire output or hardware response.

This proves only the point-in-time Accessibility state of these settings for
one Live process. It does not observe MIDI packets, establish transport/play
state, prove output silence or delivery, or substitute for MIDI capture,
hardware, or full recall acceptance evidence. The labels and exact window
contract are based on the current English macOS Live Settings UI; other UI
localizations or versions must be observed and reviewed before use.
