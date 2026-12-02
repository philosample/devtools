# Exact-window PNG capture

`python3 -m codex_devtools window capture` acquires one PNG from a current,
on-screen macOS window. The caller supplies the exact PID and exact OS window
title:

```sh
python3 -m codex_devtools window capture --pid 1234 \
  --window-title "Expression Editor" --out /private/tmp/expression-editor.png
```

The helper checks Screen Recording permission with the non-prompting
`CGPreflightScreenCaptureAccess` API. It inventories current-desktop windows and
requires one layer-zero match for the PID and title, with a nonempty OS owner and
positive bounds. Immediately before capture it repeats that exact selection and
requires the same window ID and OS owner. It invokes `screencapture` for that
window without activating, raising, resizing, or otherwise changing the app.

The parent directory must already exist. The requested path must be new and not a
symlink. Capture is staged in a private temporary directory beside the requested
path; a same-directory hard link publishes the PNG without replacing a path that
appears during capture. A failed native call, permission preflight, ambiguous
window selection, or invalid PNG leaves no final output. The JSON receipt reports
the PID, owner name, window ID/title/bounds, output path, SHA-256, byte count, and
PNG dimensions.

This command proves only the selected OS window identity and the bytes captured
from it. A caller must independently pin application/project state, interpret
what the window shows, and perform any project-specific verification or crop.
The PNG is not an AX state receipt, a Live acceptance result, or proof of control
behavior. It does not ask for Screen Recording permission; grant it separately
before use if the preflight fails.
