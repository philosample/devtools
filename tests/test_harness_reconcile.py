"""Actual Node/Python operator retirement tests; no host or musical consumer."""

import hashlib
import json
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_devtools import harness_control as client
from codex_devtools import harness_reconcile as reconcile
from codex_devtools.runtime import discover_node

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "codex_devtools/harness_mailbox.cjs"
PINS = {"artifact_sha256": "a" * 64, "components": {"driver": "b" * 64}}


def _format_child_results(results):
    lines = []
    for index, ((stdout, stderr), returncode) in enumerate(results, start=1):
        lines.extend(
            (
                f"child {index} return code: {returncode}",
                f"stdout:\n{stdout}",
                f"stderr:\n{stderr}",
            )
        )
    return "\n".join(lines)


class ReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime = discover_node()
        if not runtime["available"]:
            raise RuntimeError("actual Node required")
        cls.node = runtime["path"]

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve()
        self.root = self.directory / "mailbox"
        self.pins = self.directory / "expected.json"
        self.pins.write_text(json.dumps(PINS))
        self.pins.chmod(0o600)
        self.output = self.directory / "evidence"
        self.count = self.directory / "count"

    def launch(self, kill_second_fenced_publish=False):
        script = """
const fs=require('fs');
if (process.argv[5]==='kill-second-fenced-publish') {
  // Test-only: die after writing, before renaming, the second fenced descriptor publish.
  const rename=fs.renameSync; let fencedPublishes=0;
  fs.renameSync=(from,to)=>{
    if (String(to).endsWith('/descriptor.json') && JSON.parse(fs.readFileSync(from,'utf8')).state==='fenced' && ++fencedPublishes===2) process.kill(process.pid,'SIGKILL');
    return rename(from,to);
  };
}
const {createHarnessMailbox}=require(process.argv[1]);
const mailbox=createHarnessMailbox({root:process.argv[2],pins:JSON.parse(process.argv[3]),
 timeoutMs:100,leaseMs:1000,commands:{arm:{}},
 handle(){fs.appendFileSync(process.argv[4],'callback\\n');}});
console.log(mailbox.descriptorPath);
"""
        process = subprocess.Popen(
            [
                self.node,
                "-e",
                script,
                str(HELPER),
                str(self.root),
                json.dumps(PINS),
                str(self.count),
                "kill-second-fenced-publish" if kill_second_fenced_publish else "",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self.stop, process)
        descriptor = Path(process.stdout.readline().strip())
        self.assertTrue(
            descriptor.is_file(), process.stderr.read() if process.poll() else ""
        )
        return process, descriptor

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()  # Only this test's own stub; never a user target.
        process.communicate(timeout=3)

    def fenced(self, *, killed_mid_publish=False):
        process, descriptor = self.launch(killed_mid_publish)
        ack = client.submit(descriptor, PINS, "arm", {}, wait=2)
        self.assertEqual(ack["status"], "unknown_effect")
        until = time.monotonic() + 2
        while (
            client.status(descriptor)["state"] != "fenced" and time.monotonic() < until
        ):
            time.sleep(0.01)
        if killed_mid_publish:
            # Deterministic: the stub kills itself on its second fenced publish, after
            # the temporary file is written and before it is renamed into place.
            self.assertEqual(process.wait(timeout=10), -signal.SIGKILL)
        else:
            self.stop(process)  # Emulate an actual operator unload of our inert stub.
        return descriptor

    def command(self, descriptor):
        return [
            sys.executable,
            "-m",
            "codex_devtools",
            "harness",
            "reconcile",
            "--descriptor",
            str(descriptor),
            "--expected-pins",
            str(self.pins),
            "--assert-target-unloaded",
            "--reason",
            "Test stub unloaded",
            "--operator-evidence",
            "test fixture process terminated and waited",
            "--evidence-output",
            str(self.output),
        ]

    def run_cli(self, descriptor):
        return subprocess.run(
            self.command(descriptor),
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )

    def call(self, descriptor):
        return reconcile.reconcile(
            descriptor,
            self.pins,
            self.output,
            assert_target_unloaded=True,
            reason="test stub unloaded",
            operator_evidence="fixture process waited",
        )

    def test_preserves_unknown_effect_and_all_bytes_then_allows_fresh_registration(
        self,
    ):
        descriptor = self.fenced()
        identity, before = reconcile._snapshot(self.root, descriptor, PINS)
        result = self.run_cli(descriptor)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "retired")
        self.assertEqual(report["marker_callback_count"], 0)
        self.assertEqual(self.count.read_text(), "callback\n")
        self.assertFalse((self.root / "owner").exists())
        self.assertFalse((self.root / "reconciliation-actor").exists())
        self.assertEqual(client.status(descriptor)["state"], "fenced")
        for name, data in before.items():
            self.assertEqual((self.output / "before" / name).read_bytes(), data)
            if not name.startswith("owner/"):
                self.assertEqual((self.root / name).read_bytes(), data)
        self.assertTrue((descriptor.parent / "command.json").exists())
        self.assertTrue((descriptor.parent / "actor").is_dir())
        old_acks = list(descriptor.parent.glob("ack.*.json"))
        self.assertEqual(len(old_acks), 1)
        self.assertEqual(
            json.loads(old_acks[0].read_text())["status"], "unknown_effect"
        )
        marker = report["marker"]
        self.assertNotEqual(marker["instance"], identity["instance"])
        self.assertEqual(marker["pins"], PINS)
        self.assertEqual(marker["state"], "closed")
        self.assertEqual(marker["sequence"], 0)
        runner = json.loads((self.output / "runner.json").read_text())
        self.assertEqual(runner["callback_count"], 0)
        self.assertEqual(json.loads(Path(runner["descriptor"]).read_text()), marker)
        process, fresh = self.launch()
        self.assertNotEqual(fresh, descriptor)
        self.assertEqual(client.status(fresh)["state"], "ready")
        self.stop(process)
        self.assertEqual(
            hashlib.sha256(HELPER.read_bytes()).hexdigest(), reconcile.HELPER_SHA256
        )

    def test_oversized_serialized_intent_is_refused_before_actor_admission(self):
        descriptor = self.fenced()
        # Each non-BMP character serializes to 12 ASCII bytes, so 4096 per field
        # passes the character bound but exceeds the runner's 65536-byte read.
        emoji = "\U0001f600" * 4096
        with self.assertRaises(ValueError):
            reconcile.reconcile(
                descriptor,
                self.pins,
                self.output,
                assert_target_unloaded=True,
                reason=emoji,
                operator_evidence=emoji,
            )
        self.assertFalse((self.root / "reconciliation-actor").exists())
        self.assertFalse(self.output.exists())
        # A later, ordinary retirement attempt is not blocked by the refusal.
        self.call(descriptor)

    def test_cli_requires_assertion_reason_and_witness(self):
        descriptor = self.fenced()
        for option in ("--assert-target-unloaded", "--reason", "--operator-evidence"):
            args = self.command(descriptor)
            index = args.index(option)
            del args[index : index + (1 if option == "--assert-target-unloaded" else 2)]
            result = subprocess.run(
                args, cwd=REPO, capture_output=True, text=True, check=False
            )
            self.assertEqual(result.returncode, 2)
        for reason, witness in (("", "witness"), ("reason", " ")):
            with self.assertRaises(ValueError):
                reconcile.reconcile(
                    descriptor,
                    self.pins,
                    self.output,
                    assert_target_unloaded=True,
                    reason=reason,
                    operator_evidence=witness,
                )
        self.assertFalse(self.output.exists())
        self.assertTrue((self.root / "owner").exists())

    def test_refuses_ready_even_if_expired_and_wrong_pins_owner_or_nonce(self):
        process, ready = self.launch()
        self.stop(process)
        value = json.loads(ready.read_text())
        value["expires_at_ms"] = 0
        ready.write_text(json.dumps(value))
        self.assertNotEqual(self.run_cli(ready).returncode, 0)
        value["state"] = "fenced"
        ready.write_text(json.dumps(value))
        self.pins.write_text(json.dumps({**PINS, "artifact_sha256": "c" * 64}))
        self.assertNotEqual(self.run_cli(ready).returncode, 0)
        self.pins.write_text(json.dumps(PINS))
        owner = self.root / "owner/identity.json"
        original = owner.read_text()
        for key, wrong in (
            ("nonce", "c" * 64),
            ("instance", "00000000-0000-4000-8000-000000000000"),
            ("pins", {**PINS, "artifact_sha256": "c" * 64}),
        ):
            changed = json.loads(original)
            changed[key] = wrong
            owner.write_text(json.dumps(changed))
            self.assertNotEqual(self.run_cli(ready).returncode, 0)
        owner.write_text(original)
        self.assertFalse(self.output.exists())
        self.assertFalse((self.root / "reconciliation-actor").exists())

    def test_refuses_symlink_nonprivate_and_git_paths_without_mutation(self):
        descriptor = self.fenced()
        original = descriptor.read_bytes()
        for target in (self.pins, descriptor, self.root / "owner/identity.json"):
            with self.subTest(target=target):
                target.chmod(0o644)
                self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
                target.chmod(0o600)
        for target in (descriptor.parent, self.root, self.output.parent):
            target.chmod(0o755)
            self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
            target.chmod(0o700)
        original_pins = self.pins.read_bytes()
        self.pins.unlink()
        actual = self.directory / "pins-real.json"
        actual.write_bytes(original_pins)
        actual.chmod(0o600)
        self.pins.symlink_to(actual)
        self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
        self.pins.unlink()
        self.pins.write_bytes(original_pins)
        self.pins.chmod(0o600)
        (self.directory / ".git").mkdir()
        self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
        (self.directory / ".git").rmdir()
        (descriptor.parent / "unexpected").symlink_to(actual)
        self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
        (descriptor.parent / "unexpected").unlink()
        self.assertEqual(descriptor.read_bytes(), original)
        self.assertFalse(self.output.exists())

    def test_existing_evidence_and_existing_operator_actor_are_never_cleared(self):
        descriptor = self.fenced()
        self.output.mkdir(mode=0o700)
        (self.output / "sentinel").write_text("preserve")
        self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
        self.assertEqual((self.output / "sentinel").read_text(), "preserve")
        self.output = self.directory / "new-evidence"
        actor = self.root / "reconciliation-actor"
        actor.mkdir(mode=0o700)
        (actor / "identity.json").write_text("exclusive existing operator")
        self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
        self.assertEqual(
            (actor / "identity.json").read_text(), "exclusive existing operator"
        )
        self.assertFalse(self.output.exists())

    def test_child_results_diagnostic_contains_each_exit_and_stream(self):
        results = [
            (("admitted output", "admitted warning"), 0),
            (("refused output", "refused: actor already exists"), 2),
        ]
        self.assertEqual(
            _format_child_results(results),
            "child 1 return code: 0\n"
            "stdout:\nadmitted output\n"
            "stderr:\nadmitted warning\n"
            "child 2 return code: 2\n"
            "stdout:\nrefused output\n"
            "stderr:\nrefused: actor already exists",
        )

    def two_operator_results(self, descriptor):
        args = self.command(descriptor)
        other = args.copy()
        other[-1] = str(self.directory / "evidence-other")
        processes = [
            subprocess.Popen(
                command,
                cwd=REPO,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for command in (args, other)
        ]
        return [(p.communicate(timeout=10), p.returncode) for p in processes]

    def test_two_python_operators_admit_at_most_one(self):
        descriptor = self.fenced()
        results = self.two_operator_results(descriptor)
        self.assertEqual(
            sorted(code for _, code in results),
            [0, 2],
            _format_child_results(results),
        )
        self.assertEqual(self.count.read_text(), "callback\n")
        self.assertEqual(len(list(self.root.glob("*/descriptor.json"))), 2)

    def test_two_operators_after_stub_killed_mid_publish_admit_at_most_one(self):
        # A writer stopped between writing and renaming leaves an orphan temp file in
        # the old instance. The orphan is not a live member and must not block admission.
        descriptor = self.fenced(killed_mid_publish=True)
        orphans = list(descriptor.parent.glob("descriptor.json.*.tmp"))
        self.assertEqual(len(orphans), 1)
        orphan = orphans[0]
        orphan_bytes = orphan.read_bytes()
        results = self.two_operator_results(descriptor)
        self.assertEqual(
            sorted(code for _, code in results),
            [0, 2],
            _format_child_results(results),
        )
        admitted = [
            directory
            for directory in (self.output, self.directory / "evidence-other")
            if (directory / "outcome.json").exists()
        ]
        self.assertEqual(len(admitted), 1)
        snapshot = admitted[0] / "before" / descriptor.parent.name / orphan.name
        self.assertEqual(snapshot.read_bytes(), orphan_bytes)
        self.assertEqual(orphan.read_bytes(), orphan_bytes)
        self.assertEqual(self.count.read_text(), "callback\n")

    def test_temporary_member_names_are_exact_writer_names_only(self):
        uuid4 = "5b2b7f0b-c0c0-4133-9f82-fd5183794da5"
        instance = self.directory / "instance"
        instance.mkdir(mode=0o700)
        accepted = (
            f"descriptor.json.{uuid4}.tmp",
            f"command.json.{uuid4}.tmp",
            f"ack.{uuid4}.json.{uuid4}.tmp",
        )
        refused = (
            "descriptor.json.tmp",
            f"descriptor.json.{uuid4}.tmp.bak",
            f"descriptor.json.{uuid4}.TMP",
            f"identity.json.{uuid4}.tmp",
            f"unknown.json.{uuid4}.tmp",
            f"ack.not-a-request.json.{uuid4}.tmp",
            f"descriptor.json.{uuid4.replace('-4133-', '-1133-')}.tmp",
        )

        def put(name):
            path = instance / name
            path.write_bytes(b"{}")
            path.chmod(0o600)
            return path

        for name in accepted:
            with self.subTest(accepted=name):
                path = put(name)
                self.assertEqual(reconcile._tree(instance)[name], b"{}")
                path.unlink()
        for name in refused:
            with self.subTest(refused=name):
                path = put(name)
                with self.assertRaisesRegex(
                    ValueError, "unexpected reconciliation evidence member"
                ):
                    reconcile._tree(instance)
                path.unlink()

    def test_changed_snapshot_and_runner_error_retain_actor_and_evidence(self):
        descriptor = self.fenced()
        original = reconcile._snapshot
        calls = 0

        def changed(*args):
            nonlocal calls
            calls += 1
            identity, files = original(*args)
            if calls == 2:
                files["owner/identity.json"] += b" "
            return identity, files

        with (
            patch.object(reconcile, "_snapshot", side_effect=changed),
            self.assertRaisesRegex(ValueError, "actor retained"),
        ):
            self.call(descriptor)
        self.assertEqual(
            json.loads((self.output / "outcome.json").read_text())["status"], "unknown"
        )
        self.assertTrue((self.output / "before/owner/identity.json").is_file())
        self.assertTrue((self.root / "owner").exists())
        self.assertTrue((self.root / "reconciliation-actor").exists())

    def test_actual_runner_rechecks_owner_before_mutation(self):
        descriptor = self.fenced()
        actual_run = subprocess.run

        def changed_owner(command, **kwargs):
            owner = self.root / "owner/identity.json"
            value = json.loads(owner.read_text())
            value["nonce"] = "d" * 64
            owner.write_text(json.dumps(value))
            return actual_run(command, **kwargs)

        with (
            patch.object(
                reconcile,
                "discover_node",
                return_value={"available": True, "path": self.node},
            ),
            patch.object(reconcile.subprocess, "run", side_effect=changed_owner),
            self.assertRaisesRegex(ValueError, "actor retained"),
        ):
            self.call(descriptor)
        self.assertTrue((self.root / "owner").exists())
        self.assertFalse((self.output / "marker.json").exists())
        self.assertEqual(self.count.read_text(), "callback\n")
        self.assertEqual(client.status(descriptor)["state"], "fenced")

    def test_uncertain_runner_owner_gap_restores_exclusive_fence(self):
        descriptor = self.fenced()

        def owner_gap(*_args, **_kwargs):
            (self.root / "owner/identity.json").unlink()
            (self.root / "owner").rmdir()
            return subprocess.CompletedProcess(
                [], 1, "", "simulated runner failure after owner removal"
            )

        with (
            patch.object(
                reconcile,
                "discover_node",
                return_value={"available": True, "path": self.node},
            ),
            patch.object(reconcile.subprocess, "run", side_effect=owner_gap),
            self.assertRaisesRegex(ValueError, "actor retained"),
        ):
            self.call(descriptor)
        owner = json.loads((self.root / "owner/identity.json").read_text())
        self.assertEqual(owner["nonce"], client.status(descriptor)["nonce"])
        outcome = json.loads((self.output / "outcome.json").read_text())
        self.assertEqual(outcome["status"], "unknown")
        self.assertIn("restored", outcome["owner_fence"])
        self.assertTrue(outcome["after_sha256"])
        self.assertTrue((self.root / "reconciliation-actor").exists())

    def test_duplicate_json_and_wrong_user_are_refused(self):
        descriptor = self.fenced()
        for target in (descriptor, self.pins, self.root / "owner/identity.json"):
            original = target.read_bytes()
            target.write_bytes(b'{"duplicate":1,"duplicate":2,' + original[1:])
            self.assertNotEqual(self.run_cli(descriptor).returncode, 0)
            target.write_bytes(original)
        with (
            patch.object(reconcile.os, "getuid", return_value=-1),
            self.assertRaises(ValueError),
        ):
            self.call(descriptor)
        self.assertFalse(self.output.exists())
        self.assertFalse((self.root / "reconciliation-actor").exists())

    def test_symlink_mailbox_ancestor_is_refused(self):
        descriptor = self.fenced()
        alias = self.directory / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assertNotEqual(
            self.run_cli(alias / descriptor.parent.name / "descriptor.json").returncode,
            0,
        )
        self.assertFalse(self.output.exists())
        self.assertTrue((self.root / "owner").is_dir())


if __name__ == "__main__":
    unittest.main()
