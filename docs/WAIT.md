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

The deadline starts before the first observation, and every probe is bounded by
the time left: `ps` by at most 5 seconds, a port connect by at most 0.5 seconds.
No observation starts after the deadline. A condition seen after the deadline is
a timeout, not a met wait: the result has `status` `timeout` and `last_seen`
begins `observed after the deadline`.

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
- A `ps` call that runs out of time because of the deadline is a timeout (exit 3),
  with `last_seen` saying ps did not answer before the deadline. It is never read as
  an absent process. A `ps` call that hangs past its 5-second bound while time
  remains is an error (exit 1).

## Files and ports

- `file` ends when a regular file exists. `--json` also requires a complete, strict
  JSON document (`NaN` and `Infinity` are rejected); a partial write keeps waiting.
  Writers should publish by atomic rename. The file is opened without blocking and
  judged through that one descriptor, so a FIFO or directory is refused, not waited
  on. At most 16 MiB + 1 byte is read, and a file is judged by the bytes actually
  read. A file over 16 MiB is not parsed under `--json` (the wait keeps going). Without
  `--json` it is met with `sha256` null and `bytes` set to its size, and the
  file is not read. A file that grows past the limit while it is being read is also
  met with `sha256` null, and `bytes` is null because its size is not known. The
  result includes the byte count and SHA-256 of the bytes read
  for files within the limit.
- `port` ends when a TCP connection to `127.0.0.1:PORT` is accepted. Each connect is
  bounded by the time left. The socket is closed at once without sending data. A
  listener that accepts connections will see that brief connection, so it is not a
  silent probe.

## Result and exit status

One JSON object is printed on stdout. Exit codes: `0` condition met; `1` the wait
could not honestly begin or continue (for example a pinned process not running, or
a `ps` failure), with `status` `error`; `2` invalid arguments; `3` deadline reached,
with `status` `timeout` and `last_seen` describing the final observation. A
condition seen only after the deadline is exit 3.

## Limits

- Start times have one-second resolution, so two processes with the same PID that
  start in the same second cannot be told apart.
- Polling can miss a process that starts and exits between two observations.
- This proves only what the observed state was at each poll. It does not prove what
  a waited-for process then does, what a file means, or that a service behaves
  correctly once its port is open.
