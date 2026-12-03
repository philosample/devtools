from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from xml.sax.saxutils import quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools.ableton_set_state import inspect_set_device_named_state
from codex_devtools.cli import main


def make_set(
    blob_id: str,
    state: str,
    *,
    second_device: bool = False,
    state_name: str = "Markov Brain State",
    stored_path: str = "/tmp/Device.amxd",
    relative_path: str = "Markov Candidate/Device.amxd",
    relative_path_type: str = "3",
) -> bytes:
    blob = (json.dumps({state_name: [state]}, separators=(",", ":")) + "\0").encode()
    hex_blob = blob.hex().upper()
    device = (
        '<MxDeviceMidiEffect Id="0"><PatchSlot><Value><MxPatchRef><FileRef>'
        f"<RelativePath Value={quoteattr(relative_path)}/>"
        f"<RelativePathType Value={quoteattr(relative_path_type)}/>"
        f"<Path Value={quoteattr(stored_path)}/>"
        '<OriginalFileSize Value="21"/><OriginalCrc Value="12345"/>'
        "</FileRef></MxPatchRef></Value></PatchSlot>"
        f'<BlobSlot><Value><MxDBlob Id="{blob_id}"><Blob>{hex_blob}</Blob></MxDBlob></Value></BlobSlot>'
        "</MxDeviceMidiEffect>"
    )
    extra = device if second_device else ""
    xml = (
        '<Ableton><LiveSet><Tracks><MidiTrack Id="12"><Name><EffectiveName Value="1-Drift"/>'
        f"</Name><DeviceChain><DeviceChain><Devices>{device}{extra}</Devices></DeviceChain>"
        "</DeviceChain></MidiTrack></Tracks></LiveSet></Ableton>"
    )
    return gzip.compress(xml.encode(), mtime=0)


class AbletonSetNamedStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "state.als"
        self.device_path = (
            "/LiveSet[0]/Tracks[0]/MidiTrack[0]/DeviceChain[0]/DeviceChain[0]/"
            "Devices[0]/MxDeviceMidiEffect[0]"
        )

    def tearDown(self):
        self.temp.cleanup()

    def inspect(self, **kwargs):
        return inspect_set_device_named_state(
            self.path,
            track_id="12",
            device_id="0",
            device_path=self.device_path,
            named_state="Markov Brain State",
            **kwargs,
        )

    def test_empty_nul_terminated_state_and_blob_id_are_reported(self):
        raw = make_set("2", "")
        self.path.write_bytes(raw)
        result = self.inspect()
        self.assertEqual(
            result["schema"], "codex-devtools-ableton-set-device-named-state-v1"
        )
        self.assertEqual(result["set_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["state"]["status"], "empty")
        self.assertEqual(result["state"]["blob_id"], "2")
        self.assertEqual(result["state"]["trailing_nul_bytes"], 1)
        self.assertEqual(result["patch_file"]["stored_path"], "/tmp/Device.amxd")
        self.assertEqual(result["patch_file"]["relative_path_type"], "3")
        self.assertEqual(result["patch_file"]["original_file_size"], "21")
        self.assertEqual(result["patch_file"]["original_crc"], "12345")

    def test_nonempty_state_is_preserved(self):
        self.path.write_bytes(make_set("1", '{"version":1,"events":[]}'))
        self.assertEqual(self.inspect()["state"]["value"], '{"version":1,"events":[]}')

    def test_observed_symbol_string_pair_is_supported(self):
        blob = (
            json.dumps(
                {"tr1000_expression_state_v1": ["symbol", '{"schema":"tr1000"}']}
            )
            + "\0"
        ).encode()
        xml = make_set("1", "")
        decoded_xml = gzip.decompress(xml).decode()
        start = decoded_xml.index("<Blob>") + len("<Blob>")
        end = decoded_xml.index("</Blob>")
        decoded_xml = decoded_xml[:start] + blob.hex().upper() + decoded_xml[end:]
        self.path.write_bytes(gzip.compress(decoded_xml.encode(), mtime=0))
        result = inspect_set_device_named_state(
            self.path,
            track_id="12",
            device_id="0",
            device_path=self.device_path,
            named_state="tr1000_expression_state_v1",
        )
        self.assertEqual(result["state"]["value_kind"], "symbol_string_pair")
        self.assertEqual(result["state"]["value"], '{"schema":"tr1000"}')

    def test_missing_named_key_and_multiple_blob_slots_are_explicit(self):
        self.path.write_bytes(make_set("2", "", state_name="Different State"))
        result = self.inspect()
        self.assertEqual(result["state"]["status"], "named_state_absent")
        xml = gzip.decompress(self.path.read_bytes()).decode()
        slot = xml[
            xml.index("<BlobSlot>") : xml.index("</BlobSlot>") + len("</BlobSlot>")
        ]
        xml = xml.replace("</MxDeviceMidiEffect>", slot + "</MxDeviceMidiEffect>")
        self.path.write_bytes(gzip.compress(xml.encode(), mtime=0))
        self.assertEqual(self.inspect()["state"]["status"], "ambiguous")

    def test_moved_project_reports_conflicting_candidates_without_selecting_one(self):
        literal = self.root / "old" / "Device.amxd"
        relative = self.root / "Markov Candidate" / "Device.amxd"
        literal.parent.mkdir()
        relative.parent.mkdir()
        literal.write_bytes(b"old stored absolute bytes")
        relative.write_bytes(b"new adjacent project bytes")
        self.path.write_bytes(
            make_set(
                "2",
                "",
                stored_path=str(literal),
                relative_path="Markov Candidate/Device.amxd",
            )
        )
        result = self.inspect()["patch_file"]
        self.assertEqual(result["candidate_comparison"], "conflicting_candidate_bytes")
        self.assertEqual(result["live_resolution"], "not_inferred_by_this_reader")
        self.assertEqual(len(result["path_candidates"]), 2)
        self.assertEqual(result["path_candidates"][0]["file"]["status"], "hashed")
        self.assertEqual(result["path_candidates"][1]["file"]["status"], "hashed")

    def test_type_one_reference_is_not_given_a_guessed_relative_candidate(self):
        self.path.write_bytes(make_set("2", "", relative_path_type="1"))
        result = self.inspect()["patch_file"]
        self.assertEqual(
            result["relative_candidate_status"],
            "not_computed_type_1_semantics_unverified",
        )
        self.assertEqual(len(result["path_candidates"]), 1)

    def test_cli_lists_targets_and_inspects_exact_selected_device(self):
        self.path.write_bytes(make_set("2", ""))
        target_output = io.StringIO()
        with redirect_stdout(target_output):
            self.assertEqual(
                main(["ableton", "list-set-device-state-targets", str(self.path)]), 0
            )
        target = json.loads(target_output.getvalue())["targets"][0]
        state_output = io.StringIO()
        with redirect_stdout(state_output):
            self.assertEqual(
                main(
                    [
                        "ableton",
                        "inspect-set-device-state",
                        str(self.path),
                        "--track-id",
                        target["track_id"],
                        "--device-id",
                        target["device_id"],
                        "--device-path",
                        target["device_path"],
                        "--named-state",
                        "Markov Brain State",
                    ]
                ),
                0,
            )
        self.assertEqual(
            json.loads(state_output.getvalue())["state"]["status"], "empty"
        )

    def test_wrong_identity_is_absent_and_duplicate_ids_require_exact_path(self):
        self.path.write_bytes(make_set("2", ""))
        with self.assertRaisesRegex(ValueError, "identity is absent"):
            inspect_set_device_named_state(
                self.path,
                track_id="99",
                device_id="0",
                device_path=self.device_path,
                named_state="Markov Brain State",
            )
        self.path.write_bytes(make_set("2", "", second_device=True))
        second_path = self.device_path.replace(
            "MxDeviceMidiEffect[0]", "MxDeviceMidiEffect[1]"
        )
        with self.assertRaisesRegex(ValueError, "device path does not match"):
            inspect_set_device_named_state(
                self.path,
                track_id="12",
                device_id="0",
                device_path="/wrong",
                named_state="Markov Brain State",
            )
        selected = inspect_set_device_named_state(
            self.path,
            track_id="12",
            device_id="0",
            device_path=second_path,
            named_state="Markov Brain State",
        )
        self.assertEqual(selected["device"]["xml_path"], second_path)


if __name__ == "__main__":
    unittest.main()
