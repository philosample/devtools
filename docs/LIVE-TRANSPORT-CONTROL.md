# Guarded Live transport control

ax live-transport inspects one exact Live PID, bundle, and open Set URL. The
default is read-only:

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live \
      --set '/private/tmp/tr1000-instance-scope-20261101/TR1000-instance-scope-r61 Project/TR1000-tooling-recall-r71.als'

Mutation requires both --execute and an action. Play is limited to 1–15
seconds and requires an independently supplied output row count from 1 to 128.
The example uses 23; supply the exact count established for the target Live
Settings inventory:

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live \
      --set '/private/tmp/tr1000-instance-scope-20261101/TR1000-instance-scope-r61 Project/TR1000-tooling-recall-r71.als' \
      --execute --action play --play-for-seconds 5 --expected-output-count 23 \
      --receipt /private/tmp/live-transport-play.json

The read-only `inspect` action reuses a compiled helper from the private
`~/Library/Caches/codex-devtools/live-transport` cache. Its content-addressed
identity includes the Swift source hash, resolved compiler path, compiler hash
and version, selected Xcode developer directory, macOS SDK path/version, fixed
compiler arguments, OS version, and architecture.
The source and toolchain identity are checked again across compilation. Cache
entries are published as complete directories and include a manifest with the
compiled binary hash. Before every invocation, the wrapper requires owner-only
regular files and directories and verifies the binary hash. A symlink, unsafe
mode, malformed manifest, or hash mismatch stops inspection without running
that helper. This protects against accidental or other-user cache tampering; it
does not attest against a process running as the same user that can alter the
cache between verification and execution. No transport observations are cached:
each `inspect` still starts a fresh native process and validates its current
PID, bundle, exact Set URL, and receipt. Play, Stop, focus-window, and
position-window continue compiling into a fresh temporary directory each time.

Read-only `inspect` matches the exact Set window by `AXDocument`, then uses a
separate breadth-first bound of 2,048 visited AX rows and depth 32 for its
transport-control identity observation. This larger bound is inspect-only. It
does not qualify a Set for Play or Stop. The element count is after CFHash
deduplication, matching the existing snapshot row count convention; raw child
references are also checked against the pending queue budget before they are
added. The matcher requires one complete role/description/identifier match for
each transport control, refuses duplicate or unreadable candidates, and skips
description reads only for known title-bar button subroles that do not expose
descriptions or identifiers.

Play, explicit Stop, and the timed Stop path retain the action identity scan's
1,500-element, depth-12 bound and fresh identity/duplicate checks. Settings and
Arrangement scans also retain their shared 1,500-element, depth-12 bound. The
larger read-only identity bound is limited to one exact Set window; it does not
turn an over-limit or incomplete tree into a partial observation. A complete
exact-title snapshot of one grouped Live Set recorded 1,810 rows at observed
depth 7 under a depth-32 limit, which motivates this bounded inspection
ceiling. This is evidence for that snapshot only; the native helper does not
consume the snapshot's rows. Other Sets may expose larger trees and will still
be refused at either bound. A caller that observes a Set beyond the action
bound must refuse before opening a capture listener or dispatching Play. Each
AX message retains its two-second timeout, and the Python caller retains its
240-second native-helper timeout.

Play requires exactly the independently supplied number of output
Sync controls to be readable and all off in that inspection. The helper checks
the fresh baseline age and re-reads the complete, bounded Settings tree before
closing only the unique Settings window with its
unique enabled AXCloseButton. It confirms the exact Set window is still
focused, and requires Play, Link, Arrangement Record, and Session Record off
before starting.

After one Play press, the native helper uses a monotonic deadline and attempts
one Stop when that deadline arrives. It verifies the original Live process
generation and exact Set window on the current desktop. If another Live
window has focus, the helper can raise the original Set window and wait up to
one second to verify focus. The receipt records a successful refocus. Live must
remain in the foreground throughout. The helper reads the current Stop control
from that exact Set window, presses it once and verifies Play off.

The native helper runs independently of the Python caller's wait. Loss of Live
foreground, a process or Set identity change, or unverified focus or Stop
requires manual inspection. The receipt also reports Link or recording state
seen at the deadline. An uncertain action is never retried.

An explicit Stop can end an already playing Set without first closing Settings:

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live \
      --set '/private/tmp/tr1000-instance-scope-20261101/TR1000-instance-scope-r61 Project/TR1000-tooling-recall-r71.als' \
      --execute --action stop --receipt /private/tmp/live-transport-stop.json

The helper refuses to start Play if Link or either recording control is on.
Explicit Stop remains available for the exact Set even when those controls are
on. Stop is a verified no-op if Play is already off. Receipts are new
files and report each action as not attempted, known, or unknown. A receipt
requiring manual inspection must be inspected before another action.

Executed transport receipts carry a UUID `attempt_id` from the initial
checkpoint through the terminal write. The initial file is marked
`receipt_state: "pending"`; readers must continue waiting while it remains
pending, even though its provisional `status` is `stopped`. A completed native
action becomes `terminal_success`, a known preflight or action refusal becomes
`terminal_refusal`, and uncertain action/readback or required manual inspection
becomes `terminal_unknown`. Treat only a terminal receipt with the expected
attempt ID as the result of that invocation. Do not infer success from the
provisional status or from a receipt file merely existing.

### Cross-process Stop clock adapter

The native receipt declares
`clock_id: "devtools.macos.dispatch-time.uptime-ns/v1"`. Play/Stop
dispatch and the first verified Play OFF observation are taken from
`DispatchTime.now().uptimeNanoseconds`; the E4 terminal fields are
`stop_attempt_at_monotonic_ns` and
`stop_play_readback_at_monotonic_ns`. Decimal-string companions preserve the
full UInt64 values when JavaScript JSON parsing would round integers above
2^53. Apple documents this Dispatch clock as Mach absolute time converted to
nanoseconds, relative to boot and excluding sleep ([`DispatchTime`](https://developer.apple.com/documentation/dispatch/dispatchtime),
[`uptimeNanoseconds`](https://developer.apple.com/documentation/dispatch/dispatchtime/uptimenanoseconds));
these values are not Unix time and must not be directly compared to a CUA
`performance.now()` value.

`codex_devtools/live_transport_clock_probe.swift` prints a fresh value from
that exact native clock. Compile it to a temporary executable and keep its
bytes pinned for the caller run:

```sh
xcrun swiftc -O codex_devtools/live_transport_clock_probe.swift \
  -o /private/tmp/codex-devtools-dispatch-clock-probe
shasum -a 256 /private/tmp/codex-devtools-dispatch-clock-probe
```

Import `codex_devtools/live_transport_guard_adapter.mjs` in the CUA caller.
Call `sampleDispatchClock(probePath)` at least three times immediately before
the CUA operation and three times after the terminal E4 receipt arrives. Each
sample brackets the child probe with `performance.now()` calls, so the measured
offset interval is `dispatchUptimeMs - performanceAfterMs` through
`dispatchUptimeMs - performanceBeforeMs`. `buildDispatchClockMap` requires the
three sample intervals in each window to overlap, every child-process bracket
to stay at or below 250 ms, each inferred offset uncertainty to stay at or
below 5 ms, and the before/after offset change to stay at or below 2 ms. It
uses the midpoint offset and reports uncertainty, including sample bracketing
and floating point conversion bounds. Any malformed sample, wide bracket,
disjoint interval, excess uncertainty or drift throws; the caller must refuse
timed Apply.

`adaptE4StopReceipt(receipt, clockMap)` validates a terminal successful Stop,
then converts decimal UInt64 nanoseconds to milliseconds once and subtracts
the measured `Dispatch uptime - CUA performance` offset. It returns the
camelCase `stopAttemptAt` and `stopReadbackAt` values expected by the E1 guard,
with `clockId` set to `clockMap.clock_id`. Set the CUA clock to
`{ id: DEFAULT_CALLER_CLOCK_ID, now: () => performance.now() }`; the mapped
Stop values then use that exact runtime's monotonic millisecond domain. The
adapter refuses unknown state, uncertain Stop, wrong clock identity, invalid
decimal timestamps or malformed mappings. The offline Node regression
compiles and runs the real Swift probe in a separate process, measures the
actual offset with bounded before/after samples, checks the conversion and
negative drift/uncertainty cases. It does not operate Live or prove native
timing acceptance. That Node test proves the bridge implementation in the
Node test runtime only; it has not established that the CUA `nodeRepl` realm
uses the same `performance.now()` origin. The E1 caller must import and run the
probe inside its actual `nodeRepl` realm and return its own before/after
samples; until that read-only measurement passes under the designated
operator, cross-realm integration remains unqualified. Re-measure for every
caller run; never reuse an old offset.

### Active Play deadline checkpoint

For `action=play`, Python creates the transport receipt with mode `0600`, an
attempt UUID and `receipt_state: "pending"` before launching Swift. The native
helper can atomically replace that reserved file with
`codex-devtools-live-transport-active-v1` only after its exact Set Play control
has read back ON. The checkpoint pins the attempt UUID, PID, bundle, process
generation and launch time, exact Set URL and SHA-256, clock ID, Play press and
readback timestamps, native Stop deadline and expiry. The JSON file is fully
written and `fsync`ed to a unique owner-only temporary file before atomic
rename. The native helper continues its independent bounded Stop even when
checkpoint publication fails; the caller must then refuse because no active
checkpoint is available. Python adopts only the expected active inode and
replaces it with the terminal receipt after the native process returns.
The caller must record the owned pending file's device/inode and attempt ID
with `capturePendingCheckpointIdentity(path, attemptId)` before launching the
helper. `readActiveCheckpoint(path, pendingIdentity)` then requires the same
filesystem and attempt, a different inode, current-user ownership, mode `0600`,
one link, and a stable read. A caller that starts observing only after the
pending file has already been replaced cannot establish the pending-to-active
transition and must not use that checkpoint.

An E1 caller should wait while the receipt remains pending. Once active is
published, collect a fresh provisional clock map inside the same CUA
`nodeRepl` realm using at least three bounded Swift probe samples. The map must
be measured after observing the active checkpoint and before the click. Supply
`expectedProcessGeneration` and `expectedLaunchDateEpochMs` from the caller's
fresh, exact Live process observation; both are mandatory and must match the
checkpoint. For the launch date, pass the integer epoch-millisecond value from
that observation (for an ISO-8601 timestamp, `Date.parse(pinnedLaunchDate)`);
never copy either process pin from the checkpoint being validated. The helper
stores `process_generation` and `launch_date_epoch_ms` separately and the
adapter requires exact equality for both. Its default freshness limit is
500 ms and its minimum click safety margin is 10 ms. Callers may choose a
shorter freshness limit or larger margin, but requests above 500 ms or below
10 ms are rejected. Its
conservative latest click time is
`mapped_stop_deadline_ms - mapping_uncertainty_ms - 10 ms`; refuse if current
`performance.now()` has reached that time, if checkpoint age exceeds 500 ms,
or if any mapping bound fails. `adaptE4ActiveCheckpoint` performs that
calculation and returns `deadlineAt` in the caller clock. After the caller
finishes, take three more samples and build the final map; the terminal Stop
adapter requires this non-provisional map. This yields the pre-action deadline
from the actual native scheduled deadline and subtracts measured uncertainty
and a 10 ms action margin. A deadline guessed from Play duration or from an
after-only clock map is invalid. A pending, unknown, expired, mismatched,
forged, or stale checkpoint never authorizes the click. The offline adapter
regression covers widened age, reduced margin, missing or mismatched process
generation/date pins, and valid fresh pins. The Swift writer test exercises a
separate child process through pending → atomic active → terminal; neither test
qualifies the actual CUA runtime.

For callers that coordinate an E1 action, pass a caller-reserved canonical
`--attempt-id <uuid>` and `--pending-ack <new-path>` to explicit Play. Python
creates the first receipt inode with mode `0600`, then immediately before
launching Swift atomically publishes a final
`receipt_state: "pending"`, `launch_ready: true` version of the receipt
and waits up to `--pending-ack-timeout-seconds` (0.05–30 seconds; default 10)
for the matching acknowledgment. The E4 Node adapter's
`waitForPendingAndAcknowledge(path, ackPath, attemptId)` observes that exact
owned file, captures its device/inode and attempt, and creates an owner-only
acknowledgment containing those pins. Python verifies the ack file's owner,
mode, inode stability, attempt and pending-receipt device/inode before it may
launch the native helper. It passes the acknowledged device/inode to Swift as
`--expected-pending-device` / `--expected-pending-inode`; Swift opens the
receipt with no-follow semantics, checks descriptor metadata and exact inode
identity, reads the pending schema through that descriptor, then rechecks the
same path identity immediately before atomic active publication. A different
same-attempt pending inode is refused. Python and Node read handshake and
checkpoint JSON through no-follow descriptors and verify descriptor/path
identity after the read. A timeout or mismatch records terminal refusal with
Play and Stop marked not attempted; no helper or Play action occurs. The ack
path must be new, distinct from the receipt and share its directory.

After acknowledgment, `waitForActiveCheckpoint` waits for the exact successor
active inode. `waitForTerminalReceipt` recognizes only a same-attempt, same
clock terminal report and is bounded to 240 seconds by default. A waiter timeout
does not terminate or cancel the Python/Swift helper; the independent native
Stop keeps running. The E1 composition uses the terminal report with three
fresh after-probes and `adaptE4StopReceipt`; failures remain unknown. These
Node-side file/process APIs and `performance.now()` bridge are tested in Node.
The available CUA API documentation does not establish filesystem, subprocess
or clock-probe access from CUA `nodeRepl`, so this composition is not evidence
that it can run inside CUA or that its clock origin matches Live. Native CUA
geometry, AX target mapping and host acceptance remain separate gates.

Offline adapter and cross-process waiter checks:

```sh
PYTHONDONTWRITEBYTECODE=1 node tests/live_transport_guard_adapter.test.mjs
PYTHONDONTWRITEBYTECODE=1 node tests/live_transport_checkpoint_waiters.test.mjs
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_live_transport_control.py' -v
```

## Focus one exact Live-owned window

`focus-window` first reads a fresh `ax snapshot` and exact-set inspection. Use
one snapshot from the target PID and copy its `observed_at_utc`, target
`launch_date`, and the selected window's `identity` into the preflight call.
The identity is the decimal CFHash value shown by the snapshot. Duplicate
titles are allowed only when that exact identity and current desktop geometry
select one window. The main Set window must also resolve uniquely by its exact
AXDocument URL. A child editor may have no AXDocument; if present, it must be a
valid local file URL, and its exact string is pinned and rechecked unchanged.
This does not assert that the child document belongs to the selected Set.

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live --set /path/current.als \
      --action focus-window --expected-generation 1794118619511410 \
      --snapshot-observed-at-utc '2026-11-08T06:20:00.000Z' \
      --snapshot-launch-date '2026-11-08T06:16:59.511Z' \
      --window-identity 1685072705 --receipt /private/tmp/focus-preflight.json

Review the preflight receipt and compute its SHA-256 before execution. The
receipt expires after 30 seconds; execution pins its hash and rechecks Live
generation, exact Set-window identity, selected AX identity, geometry, desktop
window number and focus before and after activation:

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live --set /path/current.als \
      --action focus-window --execute --expected-generation 1794118619511410 \
      --preflight-receipt /private/tmp/focus-preflight.json \
      --preflight-sha256 '<reviewed SHA-256>' \
      --receipt /private/tmp/focus-result.json

The operation only activates Live and calls AXRaise on the pinned window. It
does not open, close, click, press keys, change preferences, inspect transport
controls, or launch an app. Missing or stale snapshots, process or Set changes,
ambiguous geometry, minimized/off-desktop targets and unrecognized dialogs or
sheets are refused. The known Window Sharing overlay retains the existing
exact-signature allowlist. This helper has source and mocked-policy checks;
those do not establish a native AX focus result.

An execution refusal also records separate `activate` and `raise` action states.
The caller preserves a stopped pre-action refusal only when the native helper
explicitly reports both as `not_attempted` and the receipt matches the exact
process generation, Set/window identities, preflight hash, and Set URL. If an
action may have begun, the receipt is incomplete, or either state is unknown,
the caller retains the manual-inspection requirement; it does not retry.

## Position one exact Live-owned window

`position-window` moves one AX window to a requested top-left X/Y while
preserving its size. First use a fresh `ax snapshot` for the exact PID and
copy its observation time, launch date, and selected window CFHash identity.
The read-only preflight also verifies the exact current Set, the local child
document when present, current desktop visibility, and that AXPosition is
settable. The entire requested rectangle must fit on one currently active
display. The preflight records the requested destination and original geometry.

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live --set /path/current.als \
      --action position-window --expected-generation 1794118619511410 \
      --snapshot-observed-at-utc '2026-11-08T06:20:00.000Z' \
      --snapshot-launch-date '2026-11-08T06:16:59.511Z' \
      --window-identity 1685072705 --position-x 1000 --position-y 350 \
      --receipt /private/tmp/position-preflight.json

Review that receipt and its SHA-256. Execute within 30 seconds using the same
PID, bundle, Set, and inspected process generation:

    python3 -m codex_devtools ax live-transport \
      --pid 58198 --expected-bundle-id com.ableton.live --set /path/current.als \
      --action position-window --execute --expected-generation 1794118619511410 \
      --preflight-receipt /private/tmp/position-preflight.json \
      --preflight-sha256 '<reviewed SHA-256>' \
      --receipt /private/tmp/position-result.json

Execution pins the destination from the hashed preflight, rechecks process,
Set, window identity, document, geometry, setter availability, and display
bounds, then issues exactly one AXPosition setter. It verifies the same window
at the requested X/Y with unchanged size and current-desktop visibility. It
does not activate Live or use clicks, keys, transport, preferences, devices, or
SDK calls. Any uncertain or partial result requires manual inspection before
another action; the helper never retries the position write. CLI, Swift policy,
and mocked caller checks do not establish a native positioning result.

## Recorded native findings

On 2026-11-02, a read-only inspection of the exact R71 Set in Live PID 58198
reported Play, Link, Arrangement Record, and Session Record off. An explicit
idle Stop stopped in preflight with “exact Live PID did not become frontmost”;
the receipt recorded all actions not attempted and manual inspection false, so
no transport or preference action was issued. A separate fresh Swift process
immediately reported `com.ableton.live` PID 58198 as frontmost. This is
consistent with a stale foreground observation in the helper after activation,
but does not prove the cause. The helper now pumps the current run loop during
bounded activation/focus waits and while waiting for the monotonic Stop
deadline. It does not change Spaces. This source correction still needs a
reviewed native retest before relying on it.

On 2026-11-02, a later run passed idle Stop with Play already off. A bounded
three-second Play then recorded Settings close and Play as known, attempted
Stop at its deadline, but read Play still on immediately afterward and marked
the Stop uncertain for manual review. A fresh independent inspection shortly
afterward read Play off and Link/recording controls off. This shows that the
immediate transport readback did not settle with the Stop press. The helper now
waits up to two seconds for Play-on readback, capped by the original Play
deadline, and up to two seconds after Stop for Play-off readback. Each read
rechecks PID, exact Set URL, focus, desktop visibility, unexpected dialogs, and
control identity while pumping the current run loop. Once Play AXPress is
attempted, including when its outcome is uncertain, the helper keeps the
original Stop deadline cleanup obligation active. It never retries Play or
Stop. The delayed observation is not evidence of MIDI or audible output.

This is a bounded Accessibility control for the current English Live UI and
macOS behavior. It establishes only the observed transport and preference
states of the exact Live Set. It does not prove MIDI packets, audible output,
external routing, hardware response, M4L recall, or full clean-recall
acceptance. CGWindowList current-desktop visibility checks do not switch or
create Spaces; a window that is not proven on the current desktop stops the
action.

## Exact macOS window-sharing overlay exception

The app-window guard recognizes one captured macOS window-sharing overlay
shape: an `AXWindow` with `AXDialog` subrole, title `Window`, identifier
`_NS:8`, and exactly one direct child, an enabled `AXButton` titled
`WindowSharingSessionButton` with no exposed AX identifier. This was derived
from a read-only Live window snapshot on 2026-11-05; the AX title and internal
identifier are version-specific observations, not stable public Apple API
contracts. If any field is absent or changes, the guard rejects it as an
unexpected dialog. Sheets, popovers, system dialogs, floating windows, ordinary
dialogs, and additional child controls remain rejected. The exception does not
remove the window from the bounded app-window inventory or change exact Set
URL, focus, visibility, or transport-control checks. It does not diagnose a
Space-placement cause.
