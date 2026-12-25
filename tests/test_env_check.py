from __future__ import annotations

import contextlib
import io
import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools import env_check
from codex_devtools.cli import main
from codex_devtools.quality import RUFF_VERSION

BETA_NAME = "Ableton Live 12 Beta.app"
SUITE_NAME = "Ableton Live 12 Suite.app"


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def tool_dir(
    root: Path,
    *,
    node: str | None = "v22.1.0",
    python: str | None = "Python 3.14.2",
    ruff: str | None = f"ruff {RUFF_VERSION}",
) -> Path:
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if node is not None:
        script(bin_dir / "node", f'echo "{node}"')
    if python is not None:
        script(bin_dir / "python3", f'echo "{python}"')
    if ruff is not None:
        script(bin_dir / f"ruff-{RUFF_VERSION}", f'echo "{ruff}"')
    return bin_dir


def live_bundle(
    root: Path,
    name: str = BETA_NAME,
    *,
    identifier: str = "com.ableton.live",
    short: str = "12.1b5",
    build: str = "1234",
    marker: Path | None = None,
) -> Path:
    app = root / name
    info = app / "Contents" / "Info.plist"
    info.parent.mkdir(parents=True, exist_ok=True)
    info.write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": identifier,
                "CFBundleShortVersionString": short,
                "CFBundleVersion": build,
            }
        )
    )
    # Synthetic stand-in for the Live executable: if anything runs it, the
    # marker appears and the test that owns the marker fails.
    body = f'touch "{marker}"' if marker is not None else ":"
    script(app / "Contents" / "MacOS" / "Live", body)
    return app


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class EnvCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.marker = self.root / "live-was-run"

    def tearDown(self):
        self._tmp.cleanup()

    def check_json(self, *extra: str, bin_dir: Path, app: Path):
        argv = [
            "env",
            "check",
            "--json",
            "--live-app",
            str(app),
            "--search-path",
            str(bin_dir),
            *extra,
        ]
        code, out, err = run_cli(argv)
        return code, json.loads(out), err

    def test_all_present_reports_paths_versions_and_exits_zero(self):
        bin_dir = tool_dir(self.root)
        app = live_bundle(self.root, marker=self.marker)
        code, data, err = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 0, err)
        self.assertTrue(data["available"])
        self.assertEqual(data["missing"], [])
        components = data["components"]
        self.assertEqual(components["node"]["path"], str((bin_dir / "node").resolve()))
        self.assertEqual(components["node"]["version"], "v22.1.0")
        self.assertEqual(
            components["python"]["path"], str((bin_dir / "python3").resolve())
        )
        self.assertEqual(components["python"]["version"], "3.14.2")
        self.assertEqual(
            components["ruff"]["path"],
            str((bin_dir / f"ruff-{RUFF_VERSION}").resolve()),
        )
        self.assertEqual(components["ruff"]["version"], RUFF_VERSION)
        live = components["ableton_live_12_beta"]
        self.assertEqual(live["path"], str(app.resolve()))
        self.assertEqual(live["version"], "12.1b5")
        self.assertEqual(live["build"], "1234")
        self.assertEqual(live["error"], None)

    def test_missing_component_exits_nonzero_and_names_it(self):
        bin_dir = tool_dir(self.root, ruff=None)
        app = live_bundle(self.root, marker=self.marker)
        argv = [
            "env",
            "check",
            "--live-app",
            str(app),
            "--search-path",
            str(bin_dir),
        ]
        code, _out, err = run_cli(argv)
        self.assertEqual(code, 2)
        self.assertIn("ruff", err)
        self.assertIn(f"ruff-{RUFF_VERSION}", err)
        data = self.check_json(bin_dir=bin_dir, app=app)[1]
        self.assertFalse(data["available"])
        self.assertEqual(data["missing"], ["ruff"])
        self.assertTrue(data["error"].startswith("Missing or unusable: ruff"))

    def test_missing_live_bundle_is_named_not_reported_available(self):
        bin_dir = tool_dir(self.root)
        app = self.root / BETA_NAME  # does not exist
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ableton_live_12_beta"])
        self.assertFalse(data["components"]["ableton_live_12_beta"]["available"])

    def test_ruff_version_mismatch_is_unavailable(self):
        bin_dir = tool_dir(self.root, ruff="ruff 0.16.0")
        app = live_bundle(self.root, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ruff"])
        error = data["components"]["ruff"]["error"]
        self.assertIn(RUFF_VERSION, error)
        self.assertIn("0.16.0", error)

    def test_unpinned_plain_ruff_name_is_not_accepted(self):
        bin_dir = tool_dir(self.root, ruff=None)
        script(bin_dir / "ruff", f'echo "ruff {RUFF_VERSION}"')
        app = live_bundle(self.root, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ruff"])

    def test_python_below_minimum_is_unavailable(self):
        bin_dir = tool_dir(self.root, python="Python 3.8.18")
        app = live_bundle(self.root, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["python"])
        self.assertIn("3.10", data["components"]["python"]["error"])

    def test_live_suite_bundle_is_refused_before_anything_runs(self):
        bin_dir = tool_dir(self.root)
        suite = live_bundle(self.root, SUITE_NAME, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=suite)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ableton_live_12_beta"])
        self.assertIn(
            "inside an Ableton Live Suite",
            data["components"]["ableton_live_12_beta"]["error"],
        )
        self.assertFalse(self.marker.exists())

    def test_symlink_named_beta_resolving_into_suite_is_refused(self):
        bin_dir = tool_dir(self.root)
        live_bundle(self.root, SUITE_NAME, marker=self.marker)
        link_dir = self.root / "links"
        link_dir.mkdir()
        link = link_dir / BETA_NAME
        link.symlink_to(self.root / SUITE_NAME)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=link)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ableton_live_12_beta"])
        self.assertIn(
            "inside an Ableton Live Suite",
            data["components"]["ableton_live_12_beta"]["error"],
        )
        self.assertFalse(self.marker.exists())

    def test_path_python_symlink_into_suite_folder_is_refused(self):
        bin_dir = tool_dir(self.root, python=None)
        suite_python = script(
            self.root / SUITE_NAME / "Contents" / "Resources" / "python3",
            "echo 'Python 3.14.2'",
        )
        (bin_dir / "python3").symlink_to(suite_python)
        app = live_bundle(self.root, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["python"])
        self.assertIn(
            "inside an Ableton Live Suite", data["components"]["python"]["error"]
        )

    def test_node_symlink_into_suite_is_refused_without_running_it(self):
        bin_dir = tool_dir(self.root, node=None)
        suite_node = script(
            self.root / SUITE_NAME / "Contents" / "Resources" / "node",
            f'touch "{self.marker}"; echo v22.1.0',
        )
        (bin_dir / "node").symlink_to(suite_node)
        app = live_bundle(self.root, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["node"])
        self.assertIn(
            "inside an Ableton Live Suite", data["components"]["node"]["error"]
        )
        self.assertFalse(self.marker.exists())

    def test_live_identifier_must_be_ableton_live(self):
        bin_dir = tool_dir(self.root)
        app = live_bundle(self.root, identifier="com.example.other")
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ableton_live_12_beta"])
        self.assertIn(
            "com.ableton.live",
            data["components"]["ableton_live_12_beta"]["error"],
        )

    def test_live_version_must_be_live_12(self):
        bin_dir = tool_dir(self.root)
        app = live_bundle(self.root, short="11.3.20")
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["ableton_live_12_beta"])

    def test_live_executable_is_never_run(self):
        bin_dir = tool_dir(self.root)
        app = live_bundle(self.root, marker=self.marker)
        code, _, err = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 0, err)
        self.assertFalse(self.marker.exists())

    def test_node_missing_everywhere_is_named(self):
        bin_dir = tool_dir(self.root, node=None)
        app = live_bundle(self.root, marker=self.marker)
        code, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(code, 2)
        self.assertEqual(data["missing"], ["node"])
        self.assertFalse(data["components"]["node"]["available"])

    def test_human_output_lists_components_and_names_missing_on_stderr(self):
        bin_dir = tool_dir(self.root, python=None)
        app = live_bundle(self.root, marker=self.marker)
        code, out, err = run_cli(
            ["env", "check", "--live-app", str(app), "--search-path", str(bin_dir)]
        )
        self.assertEqual(code, 2)
        for name in ("node:", "python:", "ruff:", "ableton_live_12_beta:"):
            self.assertIn(name, out)
        self.assertIn("python", err)
        self.assertNotIn("python:", err)

    def test_json_contract_matches_sibling_runtime_fields(self):
        bin_dir = tool_dir(self.root)
        app = live_bundle(self.root, marker=self.marker)
        _, data, _ = self.check_json(bin_dir=bin_dir, app=app)
        self.assertEqual(set(data), {"available", "components", "missing"})
        for name, component in data["components"].items():
            with self.subTest(component=name):
                for key in ("available", "path", "version", "provenance", "error"):
                    self.assertIn(key, component)

    def test_default_live_app_is_ableton_live_12_beta(self):
        self.assertEqual(env_check.DEFAULT_LIVE_APP.name, BETA_NAME)
        bin_dir = tool_dir(self.root)
        app = live_bundle(self.root, marker=self.marker)
        with patch.object(env_check, "DEFAULT_LIVE_APP", app):
            code, out, err = run_cli(
                ["env", "check", "--json", "--search-path", str(bin_dir)]
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out)["components"]["ableton_live_12_beta"]["path"],
            str(app.resolve()),
        )


if __name__ == "__main__":
    unittest.main()
