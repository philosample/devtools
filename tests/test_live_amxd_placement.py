"""Offline CLI tests for the one-shot AMXD placement protocol."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_devtools.cli import main


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LiveAmxdPlacementCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.package = self.root / "package"
        self.package.mkdir()
        self.artifact = self.package / "Fixture.amxd"
        self.artifact.write_bytes(b"amxd fixture bytes")
        (self.package / "manifest.json").write_bytes(b"manifest bytes")
        self.set_path = self.root / "Fixture.als"
        self.set_path.write_bytes(b"set fixture bytes")
        self.inventory = {
            p.name: sha(p.read_bytes()) for p in sorted(self.package.iterdir())
        }
        self.inventory_path = self.root / "inventory.json"
        self.inventory_path.write_text(json.dumps(self.inventory), encoding="utf-8")
        self.run = self.root / "run"
        self.sample = self._sample()

    def _sample(self, **changes: object) -> dict:
        identity = {
            "live_pid": 4200,
            "live_generation_us": 1_797_765_217_701_236,
            "finder_pid": 733,
            "finder_generation_us": 1_797_765_217_700_001,
            "finder_generation_source": "sysctl-kern-proc-pid-starttime-v1",
            "finder_window_id": 7797,
            "live_window_id": 7645,
            "track_ordinal_one_based": 32,
            "track_title": "32-MIDI",
            "track_count": 35,
            "arm_off_current": True,
            "device_detail_empty": True,
            "source_row_fully_visible": True,
            "focus_idle_clear": True,
            "stopped": True,
            "sample_rate_hz": 44100,
            "input_routing_verified": True,
        }
        geometry = {
            "source_row": {"x": 445, "y": 616, "width": 333, "height": 21},
            "source_label": {"x": 455, "y": 617, "width": 250, "height": 18},
            "source_viewport": {"x": 400, "y": 300, "width": 700, "height": 500},
            "source_window": {"x": 100, "y": 100, "width": 1400, "height": 850},
            "source_display": {"x": 0, "y": 0, "width": 2800, "height": 1700},
            "target_detail": {"x": 600, "y": 800, "width": 1000, "height": 600},
            "target_window": {"x": 0, "y": 0, "width": 2800, "height": 1700},
        }
        identity.update(changes.pop("identity", {}))
        geometry.update(changes.pop("geometry", {}))
        return {
            "status": "ready",
            "identity": identity,
            "geometry": geometry,
            "live_pixels_sha256": sha(b"live pixels"),
            "finder_pixels_sha256": sha(b"finder pixels"),
            **changes,
        }

    def _prepare_args(self) -> list[str]:
        return [
            "ax",
            "live-amxd-placement",
            "prepare",
            "--live-pid",
            "4200",
            "--live-generation-us",
            "1797765217701236",
            "--set",
            str(self.set_path),
            "--set-sha256",
            sha(self.set_path.read_bytes()),
            "--artifact",
            str(self.artifact),
            "--artifact-sha256",
            sha(self.artifact.read_bytes()),
            "--inventory",
            str(self.inventory_path),
            "--inventory-sha256",
            sha(self.inventory_path.read_bytes()),
            "--finder-pid",
            "733",
            "--finder-window-id",
            "7797",
            "--track-ordinal",
            "32",
            "--track-title",
            "32-MIDI",
            "--track-count",
            "35",
            "--out",
            str(self.run),
        ]

    def _prepare(self, sample: dict | None = None) -> tuple[int, str]:
        def adapter(action: str, _payload: dict) -> dict:
            self.assertEqual(action, "prepare")
            (self.run / "finder.png").write_bytes(b"finder png fixture")
            (self.run / "live.png").write_bytes(b"live png fixture")
            return sample or self.sample

        with patch(
            "codex_devtools.live_amxd_placement._run_adapter", side_effect=adapter
        ):
            result = main(self._prepare_args())
        digest = (
            sha((self.run / "prepared.json").read_bytes())
            if (self.run / "prepared.json").exists()
            else ""
        )
        return result, digest

    def _dispatch_args(self, digest: str) -> list[str]:
        return [
            "ax",
            "live-amxd-placement",
            "dispatch",
            "--run",
            str(self.run),
            "--prepared-digest",
            digest,
            "--confirm",
            "--review-target-footer",
            "--review-source-label-icon",
        ]

    def test_prepare_and_single_approved_dispatch(self) -> None:
        result, digest = self._prepare()
        self.assertEqual(result, 0)
        calls: list[str] = []

        def adapter(action: str, payload: dict) -> dict:
            calls.append(action)
            self.assertEqual(payload["prepared_digest"], digest)
            self.assertTrue((self.run / "intent.json").is_file())
            return {"status": "posted", "reason": "fixed drag posted"}

        with patch(
            "codex_devtools.live_amxd_placement._run_adapter", side_effect=adapter
        ):
            self.assertEqual(main(self._dispatch_args(digest)), 0)
            self.assertEqual(main(self._dispatch_args(digest)), 2)
        self.assertEqual(calls, ["dispatch"])
        receipt = json.loads((self.run / "result.json").read_text())
        self.assertEqual(receipt["status"], "posted")
        self.assertIn("not observed", receipt["postcondition"])

    def test_clipped_full_row_refuses_prepare(self) -> None:
        sample = self._sample(
            geometry={
                "source_row": {"x": 445, "y": 1040, "width": 333, "height": 21},
                "source_label": {"x": 455, "y": 1041, "width": 250, "height": 18},
                "source_viewport": {"x": 400, "y": 1000, "width": 700, "height": 150},
                "source_window": {"x": 100, "y": 100, "width": 1400, "height": 951},
            }
        )
        status, _ = self._prepare(sample)
        self.assertEqual(status, 2)
        self.assertFalse((self.run / "prepared.json").exists())

    def test_mismatched_target_refuses_prepare(self) -> None:
        status, _ = self._prepare(self._sample(identity={"track_title": "31-MIDI"}))
        self.assertEqual(status, 2)
        self.assertFalse((self.run / "prepared.json").exists())

    def test_boolean_process_identity_is_rejected(self) -> None:
        status, _ = self._prepare(self._sample(identity={"live_pid": True}))
        self.assertEqual(status, 2)
        self.assertFalse((self.run / "prepared.json").exists())

    def test_finder_generation_source_is_closed_and_old_v1_receipt_refuses(
        self,
    ) -> None:
        status, _digest = self._prepare()
        self.assertEqual(status, 0)
        prepared_path = self.run / "prepared.json"
        original = json.loads(prepared_path.read_text(encoding="utf-8"))
        for source in (None, "launchDate", "sysctl-kern-proc-pid-starttime-v2"):
            candidate = json.loads(json.dumps(original))
            if source is None:
                del candidate["sample"]["identity"]["finder_generation_source"]
            else:
                candidate["sample"]["identity"]["finder_generation_source"] = source
            prepared_path.write_text(
                json.dumps(candidate, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            candidate_digest = sha(prepared_path.read_bytes())
            with (
                self.subTest(source=source),
                patch("codex_devtools.live_amxd_placement._run_adapter") as adapter,
            ):
                self.assertEqual(main(self._dispatch_args(candidate_digest)), 2)
                adapter.assert_not_called()
            self.assertFalse((self.run / "intent.json").exists())
        prepared_path.write_text(
            json.dumps(original, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "injected Darwin kinfo_proc helper requires macOS and Swift",
    )
    def test_finder_start_production_helper_with_injected_kinfo_records(self) -> None:
        root = Path(__file__).resolve().parents[1]
        production = root / "codex_devtools" / "live_amxd_placement.swift"
        harness = root / "tests" / "live_amxd_finder_start_injected.swift"
        with tempfile.TemporaryDirectory() as directory:
            compile_source = Path(directory) / "live_amxd_placement_injected.swift"
            source_text = production.read_text(encoding="utf-8")
            main_call = "\nmain()\n"
            if not source_text.endswith(main_call):
                self.fail("production Swift entrypoint marker changed unexpectedly")
            compile_source.write_text(source_text[: -len(main_call)], encoding="utf-8")
            executable = Path(directory) / "finder-start-tests"
            subprocess.run(
                [
                    str(shutil.which("swiftc")),
                    str(compile_source),
                    str(harness),
                    "-o",
                    str(executable),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
            result = subprocess.run(
                [str(executable)],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                result.stdout.strip(), "Finder start injected tests passed"
            )

    def test_inventory_hash_and_closure_are_checked(self) -> None:
        args = self._prepare_args()
        args[args.index("--inventory-sha256") + 1] = "0" * 64
        self.assertEqual(main(args), 2)
        (self.package / "unexpected.txt").write_text("extra", encoding="utf-8")
        self.assertEqual(main(self._prepare_args()), 2)

    def test_image_drift_refuses_before_intent(self) -> None:
        status, digest = self._prepare()
        self.assertEqual(status, 0)
        (self.run / "finder.png").write_bytes(b"changed")
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(self._dispatch_args(digest)), 2)
            adapter.assert_not_called()
        self.assertFalse((self.run / "intent.json").exists())

    def test_unknown_dispatch_is_durable_and_nonzero(self) -> None:
        status, digest = self._prepare()
        self.assertEqual(status, 0)
        with patch(
            "codex_devtools.live_amxd_placement._run_adapter",
            return_value={"status": "unknown", "reason": "uncertain"},
        ):
            self.assertEqual(main(self._dispatch_args(digest)), 2)
        receipt = json.loads((self.run / "result.json").read_text())
        self.assertEqual(receipt["status"], "unknown")
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(self._dispatch_args(digest)), 2)
            adapter.assert_not_called()

    def test_dispatch_timeout_after_claim_is_persisted_unknown(self) -> None:
        status, digest = self._prepare()
        self.assertEqual(status, 0)
        with patch(
            "codex_devtools.live_amxd_placement.subprocess.run",
            side_effect=subprocess.TimeoutExpired("swift", 120),
        ):
            self.assertEqual(main(self._dispatch_args(digest)), 2)
        self.assertTrue((self.run / "intent.json").is_file())
        result = json.loads((self.run / "result.json").read_text())
        self.assertEqual(result["status"], "unknown")

    def test_explicit_visual_attestations_are_required(self) -> None:
        status, digest = self._prepare()
        self.assertEqual(status, 0)
        args = self._dispatch_args(digest)
        args.remove("--review-source-label-icon")
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            with self.assertRaises(SystemExit):
                main(args)
            adapter.assert_not_called()

    def test_cli_uses_only_fixed_swift_adapter_json_boundary(self) -> None:
        expected = self._sample()

        def run(command, *, input, **kwargs):
            self.assertEqual(command[0], "/usr/bin/swift")
            self.assertEqual(command[1].endswith("live_amxd_placement.swift"), True)
            self.assertEqual(command[2], "prepare")
            self.assertNotIn("coordinate", input)
            payload = json.loads(input)
            self.assertEqual(set(payload), {"run", "pins"})
            self.assertEqual(kwargs["timeout"], 120)
            run_path = Path(payload["run"])
            (run_path / "finder.png").write_bytes(b"finder png fixture")
            (run_path / "live.png").write_bytes(b"live png fixture")
            return subprocess.CompletedProcess(command, 0, json.dumps(expected), "")

        with patch(
            "codex_devtools.live_amxd_placement.subprocess.run", side_effect=run
        ):
            self.assertEqual(main(self._prepare_args()), 0)

    def test_python_receipts_match_native_closed_key_schema(self) -> None:
        status, digest = self._prepare()
        self.assertEqual(status, 0)
        native = (
            Path(__file__).parents[1] / "codex_devtools/live_amxd_placement.swift"
        ).read_text()
        prepared = json.loads((self.run / "prepared.json").read_text())

        def schema(pattern: str) -> set[str]:
            normalized_native = re.sub(r"\s+", "", native)
            normalized_pattern = re.sub(r"\s+", "", pattern)
            match = re.search(normalized_pattern, normalized_native, re.DOTALL)
            self.assertIsNotNone(match)
            return set(re.findall(r'"([a-z0-9_]+)"', match.group(1)))

        self.assertEqual(
            set(prepared["pins"]), schema(r'hasKeys\(rawObject\["pins"\], \[(.*?)\]\)')
        )
        self.assertEqual(set(prepared), schema(r"hasKeys\(preparedObject, \[(.*?)\]\)"))
        self.assertEqual(
            set(prepared["sample"]),
            schema(r"hasKeys\(preparedSample, \[(.*?)\]\)"),
        )
        self.assertEqual(
            set(prepared["sample"]["identity"]),
            schema(r"hasKeys\(preparedIdentity, \[(.*?)\]\)"),
        )
        self.assertEqual(
            set(prepared["sample"]["geometry"]),
            schema(r'hasKeys\(preparedSample\["geometry"\], \[(.*?)\]\)'),
        )

        with patch(
            "codex_devtools.live_amxd_placement._run_adapter",
            return_value={"status": "posted"},
        ):
            self.assertEqual(main(self._dispatch_args(digest)), 0)
        intent = json.loads((self.run / "intent.json").read_text())
        self.assertEqual(set(intent), schema(r"hasKeys\(intentObject, \[(.*?)\]\)"))

    def test_native_run_directory_set_retains_fresh_pair_through_claim(self) -> None:
        native = (
            Path(__file__).parents[1] / "codex_devtools/live_amxd_placement.swift"
        ).read_text()
        normalized = re.sub(r"\s+", "", native)
        pattern = (
            r"Set\(tryfm\.contentsOfDirectory\(atPath:run\.path\)\)==Set\(\[(.*?)\]\)"
        )
        matches = re.findall(pattern, normalized)
        actual = [set(re.findall(r'"([a-z0-9._-]+)"', match)) for match in matches]
        before_claim = {
            "prepared.json",
            "intent.json",
            "finder.png",
            "live.png",
            "fresh-finder.png",
            "fresh-live.png",
        }
        after_claim = before_claim | {"native-claim"}
        self.assertGreaterEqual(actual.count(before_claim), 2)
        self.assertIn(after_claim, actual)

    def test_set_and_sidecar_drift_refuse_before_adapter(self) -> None:
        args = self._prepare_args()
        self.set_path.write_bytes(b"changed Set")
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(args), 2)
            adapter.assert_not_called()
        self.set_path.write_bytes(b"set fixture bytes")
        (self.package / "manifest.json").write_bytes(b"changed sidecar")
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(args), 2)
            adapter.assert_not_called()

    def test_route_transport_rate_and_empty_detail_are_required(self) -> None:
        cases = (
            {"input_routing_verified": False},
            {"stopped": False},
            {"sample_rate_hz": 48000},
            {"device_detail_empty": False},
        )
        for index, change in enumerate(cases):
            self.run = self.root / f"route-{index}"
            sample = self._sample(identity=change)

            def adapter(_action: str, _payload: dict, observed=sample) -> dict:
                (self.run / "finder.png").write_bytes(b"finder")
                (self.run / "live.png").write_bytes(b"live")
                return observed

            with (
                self.subTest(change=change),
                patch(
                    "codex_devtools.live_amxd_placement._run_adapter",
                    side_effect=adapter,
                ),
            ):
                self.assertEqual(main(self._prepare_args()), 2)
                self.assertFalse((self.run / "prepared.json").exists())

    def test_hidden_arm_requires_pinned_history_and_review(self) -> None:
        sample = self._sample(identity={"arm_off_current": False})
        self.run = self.root / "arm-missing"

        def missing_arm_adapter(_action: str, _payload: dict) -> dict:
            (self.run / "finder.png").write_bytes(b"finder")
            (self.run / "live.png").write_bytes(b"live")
            return sample

        with patch(
            "codex_devtools.live_amxd_placement._run_adapter",
            side_effect=missing_arm_adapter,
        ) as adapter:
            self.assertEqual(main(self._prepare_args()), 2)
            adapter.assert_called_once()
        evidence = self.root / "arm-evidence.json"
        evidence.write_bytes(b"independent arm off evidence")
        args = self._prepare_args() + [
            "--arm-evidence",
            str(evidence),
            "--arm-evidence-sha256",
            sha(evidence.read_bytes()),
        ]

        def prepare_hidden_arm(action: str, _payload: dict) -> dict:
            self.assertEqual(action, "prepare")
            (self.run / "finder.png").write_bytes(b"f")
            (self.run / "live.png").write_bytes(b"l")
            return sample

        with patch(
            "codex_devtools.live_amxd_placement._run_adapter",
            side_effect=prepare_hidden_arm,
        ):
            self.run = self.root / "arm-run"
            args[args.index("--out") + 1] = str(self.run)
            self.assertEqual(main(args), 0)
        digest = sha((self.run / "prepared.json").read_bytes())
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(self._dispatch_args(digest)), 2)
            adapter.assert_not_called()
        approved = self._dispatch_args(digest) + ["--review-arm-history"]
        with patch(
            "codex_devtools.live_amxd_placement._run_adapter",
            return_value={"status": "posted"},
        ):
            self.assertEqual(main(approved), 0)

    def test_expired_and_future_review_clocks_refuse_without_adapter(self) -> None:
        status, _digest = self._prepare()
        self.assertEqual(status, 0)
        prepared_path = self.run / "prepared.json"
        original = json.loads(prepared_path.read_text())
        cases = ((4_909_999, 4_909_999_999), (5_000_001, 5_000_000_001))
        for created_wall, created_mono in cases:
            candidate = dict(original)
            candidate["created_unix_ms"] = created_wall
            candidate["created_monotonic_ns"] = created_mono
            prepared_path.write_text(
                json.dumps(candidate, sort_keys=True, separators=(",", ":")) + "\n"
            )
            digest_now = sha(prepared_path.read_bytes())
            with (
                patch(
                    "codex_devtools.live_amxd_placement.time.time_ns",
                    return_value=5_000_000_000_000,
                ),
                patch(
                    "codex_devtools.live_amxd_placement.time.monotonic_ns",
                    return_value=5_000_000_000,
                ),
                patch("codex_devtools.live_amxd_placement._run_adapter") as adapter,
            ):
                self.assertEqual(main(self._dispatch_args(digest_now)), 2)
                adapter.assert_not_called()
        prepared_path.write_text(
            json.dumps(original, sort_keys=True, separators=(",", ":")) + "\n"
        )

    def test_adapter_timeout_malformed_and_nonzero_refusal_are_not_ready(self) -> None:
        cases = (
            subprocess.TimeoutExpired("swift", 120),
            subprocess.CompletedProcess(["swift"], 0, "not-json", ""),
            subprocess.CompletedProcess(
                ["swift"], 2, json.dumps({"status": "refused", "reason": "guard"}), ""
            ),
        )
        for index, result in enumerate(cases):
            self.run = self.root / f"adapter-{index}"
            with (
                self.subTest(result=type(result).__name__),
                patch(
                    "codex_devtools.live_amxd_placement.subprocess.run",
                    side_effect=result if isinstance(result, BaseException) else None,
                    return_value=None if isinstance(result, BaseException) else result,
                ),
            ):
                self.assertEqual(main(self._prepare_args()), 2)

    def test_wrong_prepared_digest_and_missing_sample_fields_refuse(self) -> None:
        sample = self._sample()
        del sample["identity"]["track_count"]
        with patch(
            "codex_devtools.live_amxd_placement._run_adapter", return_value=sample
        ):
            self.assertEqual(main(self._prepare_args()), 2)
        self.assertFalse((self.run / "prepared.json").exists())
        self.run = self.root / "second-run"
        status, _digest = self._prepare()
        self.assertEqual(status, 0)
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(self._dispatch_args("0" * 64)), 2)
            adapter.assert_not_called()

    def test_copied_or_wrong_mode_run_is_rejected(self) -> None:
        status, digest = self._prepare()
        self.assertEqual(status, 0)
        copied = self.root / "copy"
        shutil.copytree(self.run, copied)
        copied_args = self._dispatch_args(digest)
        copied_args[copied_args.index("--run") + 1] = str(copied)
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(copied_args), 2)
            adapter.assert_not_called()
        self.assertTrue((self.run / "prepared.json").exists())
        self.run.chmod(0o755)
        with patch("codex_devtools.live_amxd_placement._run_adapter") as adapter:
            self.assertEqual(main(self._dispatch_args(digest)), 2)
            adapter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
