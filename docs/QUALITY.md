# Python quality tooling

The studio repositories use Ruff `0.17.3` for linting and formatting and Lefthook `2.2.2` to run fast staged-file checks. Each repository pins the behavior in `ruff.toml` and `lefthook.yml`. The hook runs `ruff check` and `ruff format --check` on staged `*.py` paths. It never applies fixes, edits files, or stages content. The Lefthook glob skips a commit with no staged Python files.

## Install and verify

From this checkout, install the exact, versioned tools with pipx:

```sh
python3 -m codex_devtools.quality bootstrap --dry-run
python3 -m codex_devtools.quality bootstrap
python3 -m codex_devtools.quality doctor
```

The bootstrap installs `ruff-0.17.3` and `lefthook-2.2.2`. It checks that the pipx bin directory is on `PATH` before writing, even when a compatible `lefthook` already resolves, because hook commands invoke the pinned Ruff name directly. Doctor verifies that both pinned executables are available at their recorded paths and that bare `ruff-0.17.3` and `lefthook` commands resolve to the required versions; it refuses a shadowing wrong-version command. If `lefthook` is not already on `PATH`, bootstrap creates a `~/.local/bin/lefthook` symlink to the pinned executable, because generated Git hook shims invoke `lefthook` by its normal command name. It refuses to replace a different version. A local receipt at `~/.local/state/codex-devtools/quality-tools.json` records the pipx bin/home paths and each component it created, updating after each install so a partial setup can still be removed. Removal refuses to run from a different pipx context; restore the recorded `PIPX_BIN_DIR` and `PIPX_HOME`, then retry. To reverse only that setup, run:

```sh
python3 -m codex_devtools.quality remove
```

Install the hooks for a repository only after its tooling config has been reviewed and merged. First inspect `git config --show-origin --get core.hooksPath`, `git rev-parse --git-path hooks`, and existing non-sample hook files. `lefthook install` writes into the selected hooks directory; do not replace a custom hook or a shared hook path. `lefthook uninstall` removes Lefthook's installed shims. The hooks are separate from the tracked config and may be installed or removed per local repository.

## Pytest regression runner and Lefthook pre-push

The CLI itself stays standard-library-only. Its **development test runner** is pytest; the existing `unittest.TestCase` classes are supported directly by pytest and do not require wholesale conversion.

Keep **one** test environment per project, created once in the main checkout (the repository that owns `.git`, not a linked worktree):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pytest -q
```

Linked worktrees never get their own `.venv`. `scripts/find-test-python.sh` picks the interpreter for pre-push in this order: the main checkout's `.venv/bin/python`, then the pipx pytest venv (`$PIPX_HOME/venvs/pytest/bin/python` when `PIPX_HOME` is set, otherwise `~/.local/pipx` or `~/Library/Application Support/pipx`). A candidate counts only if it can `import pytest`. The script never creates a venv, and a worktree-local `.venv` is never used. With no match it fails and names the main checkout to set up.

Pytest discovery is configured in `pytest.ini` and excludes the separate Node `.test.mjs` checks.

After reviewing `core.hooksPath` and any existing non-sample hooks, install tracked Lefthook hooks with the following commands.

```sh
python3 -m codex_devtools.quality bootstrap
python3 -m codex_devtools.quality doctor
git config --show-origin --get core.hooksPath || true
git rev-parse --git-path hooks
lefthook install
lefthook run pre-push --no-auto-install
```

Lefthook **pre-commit** runs Ruff check and format check on staged Python files.
The **pre-push** hook clears Git's repository-local environment, then runs
pytest with the interpreter from `scripts/find-test-python.sh` (see above) so
test subprocesses discover their own temporary repositories. A missing test
environment or failed test stops the push. Hook installation is a separate
local step. Linked worktrees can share the active hooks directory, so review
any existing hooks first.

A push to a Git remote does not prove that these checks passed on another machine; review local tool and test output before reporting that status.

## Hosted regression checks

The [GitHub Actions workflow](../.github/workflows/regression.yml) runs on pull
requests and pushes to `main`. The Linux job (Ubuntu, Python 3.14, Node 24) runs
every pytest test not listed in `tests/macos-only.txt`, the doctor check, the
MaxFormat unittests, the Node Save As fake-app tests, and Bash syntax checks for
both RustDesk scripts. It also runs both Lefthook integration tests, which
require the pinned Ruff and Lefthook releases; CI installs them, verifies the
executable versions, and requires the hook tests. The macOS job (`Offline
regression (macOS)`) runs only the listed tests that need macOS: Swift/AX
compiles and macOS paths such as `/private/tmp`. Real Live, Max, MIDI, RustDesk,
and hardware operation require separate acceptance.

## Run checks

After staging Python changes, run the same checks manually with
`lefthook run pre-commit --no-auto-install`. The flag keeps manual checks from
synchronizing the Git hook shims, which linked worktrees can share. Lefthook
filters staged file names and quotes paths with spaces. It checks the working
tree versions, so unstaged edits in a partially staged file can affect the
result. The check leaves the index and working tree intact.

For local checks or CI over an explicit changed-file list, run:

```sh
ruff-0.17.3 check --force-exclude -- path/to/file.py "path with spaces.py"
ruff-0.17.3 format --check --force-exclude -- path/to/file.py "path with spaces.py"
```

Pass only changed Python paths to these commands. The project uses incremental Ruff adoption because untouched files still have lint and format findings. The hosted workflow covers functional regression checks and the local pre-commit hook covers Ruff.

When a check fails, review fixes on specific files:

```sh
ruff-0.17.3 check --fix -- path/to/file.py
ruff-0.17.3 format -- path/to/file.py
git diff -- path/to/file.py
git diff --cached -- path/to/file.py
```

Ruff applies only fixes marked safe by default; `ruff.toml` also keeps `unsafe-fixes` disabled. Review and stage intended hunks yourself, especially when the file was partially staged. Ruff formats Python only; legacy Max JavaScript remains unchanged.

## Proposed global guidance

The following concise text is proposed for `~/.codex/AGENTS.md`; it is review-only and has not been installed:

> Before committing, discover and use repository-configured Lefthook hooks when present, and run the repository's documented Ruff checks on changed Python paths. Keep hooks check-only. For repairs, run Ruff safe fixes only on explicit reviewed paths, inspect both staged and unstaged diffs, and stage intended hunks manually. Preserve partially staged changes. Do not run blanket autoformat or mass fixes, and do not apply a JavaScript formatter to legacy Max code without an explicit dialect-safe decision. Before a merge or other consequential follow-up, run prerequisite verification separately and confirm its result; do not put the follow-up in a shell sequence that continues after a failed check.

## References

- [Ruff installation and versioned installs](https://docs.astral.sh/ruff/installation/)
- [Ruff configuration settings](https://docs.astral.sh/ruff/settings/)
- [Ruff formatter and check mode](https://docs.astral.sh/ruff/formatter/)
- [Lefthook installation](https://github.com/evilmartians/lefthook/blob/master/docs/install.md)
- [Lefthook staged-file templates and path quoting](https://lefthook.dev/configuration/run/)
- [Lefthook glob filtering and skipped no-match commands](https://lefthook.dev/configuration/glob/)
- [Lefthook releases](https://github.com/evilmartians/lefthook/releases)
