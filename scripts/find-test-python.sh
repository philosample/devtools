#!/bin/sh
# Print the Python that runs this checkout's pytest suite, or fail.
#
# One test environment per project, in the main checkout (the parent of the
# shared Git directory). Linked worktrees never get their own .venv, and a
# worktree-local .venv is never used. Order:
#   1. <main checkout>/.venv/bin/python
#   2. the pipx pytest venv: $PIPX_HOME/venvs/pytest/bin/python when PIPX_HOME
#      is set, else ~/.local/pipx or ~/Library/Application Support/pipx.
# A candidate is used only if it is executable and can `import pytest`.
# This script never creates a virtual environment.
set -eu

fail() {
	printf '%s\n' "find-test-python: $*" >&2
	exit 1
}

pick() {
	if [ -f "$1" ] && [ -x "$1" ] && "$1" -c 'import pytest' >/dev/null 2>&1; then
		printf '%s\n' "$1"
		exit 0
	fi
}

common_dir=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) ||
	fail "not inside a Git checkout"
main_root=$(cd "$common_dir/.." && pwd -P) ||
	fail "cannot resolve the main checkout from $common_dir"

pick "$main_root/.venv/bin/python"

if [ -n "${PIPX_HOME:-}" ]; then
	pick "$PIPX_HOME/venvs/pytest/bin/python"
else
	pick "${HOME:-}/.local/pipx/venvs/pytest/bin/python"
	pick "${HOME:-}/Library/Application Support/pipx/venvs/pytest/bin/python"
fi

fail "no Python with pytest found. Create the project environment once in the main checkout ($main_root): python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-test.txt. Worktree-local .venv directories are not used."
