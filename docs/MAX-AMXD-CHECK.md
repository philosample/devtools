# Read-only AMXD static check

```sh
python3 -m codex_devtools max amxd-check path/to/device.amxd [more.amxd ...] [--json]
```

`max amxd-check` reads one or more built `.amxd` files and reports static
findings about the saved patcher graph. It reuses the existing AMXD decoder and
the `max validate` graph checks. It does not run Max, Live, JavaScript, or gen~
code, and it never writes, rewrites, or moves a file. Passing these checks is
not proof that a device loads, sounds right, or recalls correctly in Live.

## Checks

| Id | Finding | Severity |
| --- | --- | --- |
| a | A cord whose endpoint box ID is missing, or whose source outlet or destination inlet is outside the box's saved `numoutlets`/`numinlets`. | error |
| b | A `send`, `s`, `receive`, `r`, `send~`, `receive~`, `buffer~`, `table`, `coll`, or `pattr` whose first non-attribute argument does not start with `---`. Names are checked in root and inline subpatchers. Names inside `gen~` are local to the gen patcher and are skipped. | warning |
| c | A `live.*` parameter with no stored initial value: `saved_attribute_attributes.valueof` is missing, `parameter_initial` is missing or empty, or `parameter_initial_enable` is not 1. Non-parameter live objects such as `live.banks` are not checked. | warning |
| d | A `gate` or `selector~` whose control inlet 0 has no incoming cord and no argument default. For `selector~`, a second positional integer argument counts as the initial-input default. `gate` has no such default in this check, so an unconnected control inlet is always reported. | warning |
| e | Every `codebox` in every patcher, with its patcher path, box ID, and whether its code is non-empty. | info |

Errors also cover a file that cannot be read, a non-AMXD input, and a wrapper
with no readable root patch. Positional arguments are read as the text before
the first `@attribute`, so `selector~ 2 @ramptime 10` has no default.

## Exit status and output

Exit status is 1 when any file has an error, and 0 when there are only warnings
or info. Any missing or unreadable input is itself an error. Each file is checked
even if an earlier one fails. Text mode prints one block per file and a summary.
`--json` prints `{"files": [...], "summary": {...}}`, where each file reports
`format`, `graph` counts, `errors`, `warnings`, and `info`.

## Limits

- Inlet and outlet counts come from the saved `numinlets`/`numoutlets` fields;
  they are not recomputed from object definitions.
- The `---` rule is a naming check only. It does not decide whether a name is
  intended to be shared, and it does not inspect `varname` or `pattr` storage.
- The `selector~` default rule treats the second positional integer as the
  initial input. This is an assumption from the object's documented arguments,
  not verified against a running Max instance.
- Frozen devices with an embedded `mx@c` archive are checked on the root patch
  only. Other archive entries are not parsed.
- The check reports saved state only. It does not show whether a `live.*`
  parameter's stored value is applied, or whether a warning matters at runtime.
