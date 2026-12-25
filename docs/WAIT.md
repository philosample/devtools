# Bounded waits

`python3 -m codex_devtools wait` waits once for one condition and prints one JSON
object. Every wait has a required deadline. It observes only: it never sends a
signal to a process and never connects anywhere except `127.0.0.1` for a port check.

```sh
python3 -m codex_devtools wait process --end --pid 4242 \
  --start-time "Fri Dec 25 11:31:02 2026" --timeout-seconds 30
python3 -m codex_devtools wait process --start --pid 4242 --timeout-seconds 30
python3 -m codex_devtools wait file --path /private/tmp/run/state.json --json --timeout-seconds 60
python3 -m codex_devtools wait port --port 8080 --timeout-seconds 10
```

Common options: `--timeout-seconds` (required, finite and greater than zero) and
`--poll-seconds` (default 0.25, at most 60).

## Process identity

Process state comes from `ps`. Identity is the PID plus its `ps` start time, and a
reused PID does not match the old process.

- `--end` needs the process to be running (not a zombie) at the first observation.
  Its start time is pinned: `--start-time` if given, otherwise the value seen at
  first observation (reported as `identity.source`). The wait ends when the PID is
  absent, is a zombie, or now carries a different start time (`met_by` is
  `absent`, `exited_unreaped`, or `replaced`). If the pinned process is not running
  at the first observation, the command refuses with exit 1 rather than report an
  end.
- `--start` needs the PID to be free at the first observation, and ends when a
  process with that PID is seen (`met_by` is `started`).
- A `ps` failure or unexpected output is an error (exit 1), never an absent process.

## Files and ports

- `file` ends when a regular file exists. `--json` also requires a complete, strict
  JSON document (`NaN` and `Infinity` are rejected); a partial write keeps waiting.
  Writers should publish by atomic rename. Files over 16 MiB are not parsed under
  `--json`. The result includes the byte count and SHA-256 of the bytes read.
- `port` ends when a TCP connection to `127.0.0.1:PORT` is accepted. The socket is
  closed at once without sending data. A listener that accepts connections will
  see that brief connection, so it is not a silent probe.

## Result and exit status

One JSON object is printed on stdout. Exit codes: `0` condition met; `1` the wait
could not honestly begin or continue (for example a pinned process not running, or
a `ps` failure), with `status` `error`; `2` invalid arguments; `3` deadline reached,
with `status` `timeout` and `last_seen` describing the final observation.

## Limits

- Start times have one-second resolution, so two processes with the same PID that
  start in the same second cannot be told apart.
- Polling can miss a process that starts and exits between two observations.
- This proves only what the observed state was at each poll. It does not prove what
  a waited-for process then does, what a file means, or that a service behaves
  correctly once its port is open.
