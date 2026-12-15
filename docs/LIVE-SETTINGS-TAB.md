# Open Live Settings on Tempo & MIDI

`ax live-settings-tab` is a narrow macOS Accessibility action for one exact
Ableton Live process and one exact Set window. The default command is a
read-only preflight. It verifies the process PID, bundle identifier, launch
generation, the exact named Live window on the current Desktop, and the
`Live > Settings...` AX menu item. If a unique Settings window is already open,
it also checks for the `Tempo & MIDI` radio button with identifier
`midiTabButton`.

First inspect the exact target window. Replace the example PID and title with
the current values from the designated operator's process/window observation:

```sh
python3 -m codex_devtools ax live-settings-tab \
  --pid 12345 \
  --expected-bundle-id com.ableton.live \
  --window-title "Exact visible Set window title"
```

Review the returned `target.process_generation` token. To open Settings and
press the Tempo & MIDI tab, repeat with that token and `--execute`:

```sh
python3 -m codex_devtools ax live-settings-tab \
  --pid 12345 \
  --expected-bundle-id com.ableton.live \
  --window-title "Exact visible Set window title" \
  --expected-generation PROCESS_GENERATION_FROM_INSPECTION \
  --execute
```

Execution checks that the exact named Live window is already on the current
Desktop before activating the same PID. It rechecks process generation and
foreground/focus before each AX press. It never invokes AppleEvents, keystrokes,
coordinates, Space switching, or permission prompts. It presses only the exact
`Live > Settings...` menu item and the unique Tempo & MIDI radio button whose identifier is
`midiTabButton`. AX traversal is bounded to 64 windows, 512 elements and depth
16 for Settings, and 128 elements and depth 8 for the menu. Every AX message has
a two-second timeout and readiness waits are bounded to five seconds. An
uncertain result is reported without retry.

The command reads back the tab radio button's selected value after its AX press.
It does not read or change any MIDI preference checkbox values. The coordinator
must inspect the complete Settings tree and verify the required checkbox values
independently. This is not Live-host acceptance, a MIDI isolation assertion, or
MIDI delivery evidence.

## Explicit Beta target when another Live edition is running

The ordinary command above intentionally refuses when more than one running
process has `com.ableton.live`. An explicit Beta mode is available only when the
operator has a fresh, independently observed PID, launch generation, canonical
Live Beta app/executable path, exact Set AXDocument URL, and Set SHA-256. It
does not choose a process from bundle enumeration. It binds the supplied PID to
the Beta app at the exact paths, requires that it be the only running process
from that app path, selects one AX window by the exact title and document URL,
and rechecks process generation, app paths, Set URL and Set bytes at each action
barrier. The Set must be a canonical local `.als` regular file without symlink
resolution; reads are bounded to 128 MiB. Any unavailable or changed identity
refuses. The default unique-bundle guard is unchanged.

For read-only inspection, supply all Beta pins and a generation from the same
fresh operator observation:

```sh
python3 -m codex_devtools ax live-settings-tab \
  --pid 12345 \
  --expected-bundle-id com.ableton.live \
  --window-title "Exact visible Set window title" \
  --expected-generation PROCESS_GENERATION \
  --beta-target \
  --expected-app-bundle-path "/Applications/Ableton Live 12 Beta.app" \
  --expected-executable-path "/Applications/Ableton Live 12 Beta.app/Contents/MacOS/Live" \
  --expected-document-url "file:///exact/percent-encoded/Set.als" \
  --expected-set-sha256 LOWERCASE_64_CHARACTER_SET_SHA256
```

The helper emits the v2 receipt only for this mode. A `ready` v2 receipt reports
that its complete target identity check passed. If executing the menu/tab action,
repeat the same command and pins from a current observation and add both
`--execute` and the same `--expected-generation`; inspect any refusal or
uncertain result manually before another attempt. Do not reuse archived PID,
generation, URL, or hash values. The Beta mode only addresses app targeting; it
does not read or change MIDI Sync/input preferences and does not establish Live,
MIDI, or product acceptance.
When handing the Set to guarded `ax live-transport --action play`, leave the
Tempo & MIDI Settings window open: Play's Sync preflight requires the open
Settings window to read the output Sync controls, then closes it after
isolation.

Focused source and command-boundary checks:

```sh
.venv/bin/python -m pytest -q tests/test_live_settings_tab.py
swiftc -framework ApplicationServices -framework AppKit -framework CoreGraphics \
  codex_devtools/live_settings_tab.swift -o /tmp/codex-live-settings-tab-check
```

Those checks do not launch Live or perform an AX action. Native operation is
reserved for the designated desktop operator.
