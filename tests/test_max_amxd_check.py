import contextlib
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools.cli import main
from codex_devtools.max_amxd_check import check_amxd


def amxd(patch) -> bytes:
    """Wrap a synthetic patch as an AMXD ptch payload (same layout as test_devtools)."""
    body = json.dumps(patch).encode()
    return (
        b"ampf"
        + struct.pack("<I", 4)
        + b"mmmm"
        + b"meta"
        + struct.pack("<II", 4, 1)
        + b"ptch"
        + struct.pack("<I", len(body))
        + body
    )


def box(box_id, text=None, maxclass="newobj", inlets=1, outlets=1, **extra):
    row = {
        "id": box_id,
        "maxclass": maxclass,
        "numinlets": inlets,
        "numoutlets": outlets,
    }
    if text is not None:
        row["text"] = text
    row.update(extra)
    return {"box": row}


def cord(src, src_outlet, dst, dst_inlet):
    return {"patchline": {"source": [src, src_outlet], "destination": [dst, dst_inlet]}}


def device(boxes, lines=()):
    return {"patcher": {"boxes": list(boxes), "lines": list(lines)}}


def live_slider(box_id, initial=None, enable=1, initial_enable=1, valueof=True):
    row = {
        "id": box_id,
        "maxclass": "live.slider",
        "numinlets": 1,
        "numoutlets": 2,
        "parameter_enable": enable,
    }
    if valueof:
        param = {"parameter_longname": box_id, "parameter_type": 0}
        if initial is not None:
            param["parameter_initial"] = initial
        if initial_enable is not None:
            param["parameter_initial_enable"] = initial_enable
        row["saved_attribute_attributes"] = {"valueof": param}
    return {"box": row}


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def write_amxd(directory, name, patch):
    path = Path(directory) / name
    path.write_bytes(amxd(patch))
    return path


class CordAndPortTests(unittest.TestCase):
    def check(self, patch):
        with tempfile.TemporaryDirectory() as tmp:
            return check_amxd(write_amxd(tmp, "d.amxd", patch))

    def test_clean_device_has_no_findings(self):
        patch = device(
            [
                box("src", "r ---clock", inlets=0, outlets=1),
                box("sink", "print", inlets=1, outlets=0),
            ],
            [cord("src", 0, "sink", 0)],
        )
        report = self.check(patch)
        self.assertEqual(report["format"], "amxd")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["info"], [])

    def test_cord_to_missing_box_is_an_error(self):
        report = self.check(
            device(
                [box("src", "r ---x", inlets=0, outlets=1)],
                [cord("src", 0, "ghost", 0)],
            )
        )
        self.assertTrue(
            any("unknown destination" in e and "ghost" in e for e in report["errors"])
        )

    def test_out_of_range_outlet_and_inlet_are_errors(self):
        patch = device(
            [
                box("a", "t b", inlets=1, outlets=1),
                box("b", "print", inlets=1, outlets=0),
            ],
            [cord("a", 3, "b", 0), cord("a", 0, "b", 2)],
        )
        report = self.check(patch)
        self.assertTrue(any("invalid source port" in e for e in report["errors"]))
        self.assertTrue(any("invalid destination port" in e for e in report["errors"]))

    def test_unreadable_or_non_amxd_input_is_an_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            garbage = Path(tmp) / "garbage.amxd"
            garbage.write_bytes(b"not a device")
            self.assertTrue(check_amxd(garbage)["errors"])
            plain = Path(tmp) / "plain.json"
            plain.write_text(json.dumps(device([])))
            report = check_amxd(plain)
            self.assertTrue(
                any("expected an AMXD wrapper" in e for e in report["errors"])
            )


class SharedNameTests(unittest.TestCase):
    def warnings_for(self, *texts):
        boxes = [
            box(f"o{i}", text, inlets=0, outlets=0) for i, text in enumerate(texts)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            return check_amxd(write_amxd(tmp, "n.amxd", device(boxes)))

    def test_unprefixed_names_warn_and_prefixed_names_do_not(self):
        report = self.warnings_for(
            "send transport",
            "r ---clock",
            "receive~ hz",
            "s ---bus",
            "buffer~ wave 0",
            "table ---shape",
            "coll data",
            "pattr gain",
        )
        self.assertEqual(report["errors"], [])
        flagged = " | ".join(report["warnings"])
        self.assertEqual(len(report["warnings"]), 5)
        for name in ("'transport'", "'hz'", "'wave'", "'data'", "'gain'"):
            self.assertIn(name, flagged)
        self.assertNotIn("'clock'", flagged)
        self.assertNotIn("'bus'", flagged)
        self.assertNotIn("'shape'", flagged)

    def test_unnamed_shared_objects_and_attributes_are_not_names(self):
        report = self.warnings_for(
            "coll", "table", "send @comment hi", "buffer~ @size 10"
        )
        self.assertEqual(report["warnings"], [])

    def test_names_inside_inline_subpatchers_are_checked(self):
        child = device([box("c", "receive hz", inlets=0, outlets=1)])["patcher"]
        parent = {
            "patcher": {
                "boxes": [
                    {
                        "box": {
                            "id": "p",
                            "maxclass": "newobj",
                            "text": "p inner",
                            "numinlets": 0,
                            "numoutlets": 0,
                            "patcher": child,
                        }
                    }
                ],
                "lines": [],
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            report = check_amxd(write_amxd(tmp, "sub.amxd", parent))
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("root/p inner", report["warnings"][0])


class LiveParameterTests(unittest.TestCase):
    def check(self, *boxes):
        with tempfile.TemporaryDirectory() as tmp:
            return check_amxd(write_amxd(tmp, "p.amxd", device(list(boxes))))

    def test_parameter_with_stored_initial_value_is_clean(self):
        report = self.check(live_slider("ok", initial=[64.0]))
        self.assertEqual(report["warnings"], [])

    def test_parameter_without_stored_value_warns(self):
        cases = {
            "no valueof": live_slider("a", valueof=False),
            "no parameter_initial": live_slider("b"),
            "empty parameter_initial": live_slider("c", initial=[]),
            "initial disabled": live_slider("d", initial=[1.0], initial_enable=0),
        }
        for label, row in cases.items():
            with self.subTest(label):
                report = self.check(row)
                self.assertEqual(len(report["warnings"]), 1, report["warnings"])
                self.assertIn("no stored initial value", report["warnings"][0])
                self.assertEqual(report["errors"], [])

    def test_non_parameter_live_objects_are_not_checked(self):
        report = self.check(
            box("banks", "live.banks", inlets=1, outlets=1),
            box("scope", None, maxclass="live.scope~", inlets=1, outlets=0),
        )
        self.assertEqual(report["warnings"], [])


class GateDefaultTests(unittest.TestCase):
    def check(self, *boxes_and_lines):
        boxes = [b for b in boxes_and_lines if isinstance(b, dict) and "box" in b]
        lines = [b for b in boxes_and_lines if isinstance(b, dict) and "patchline" in b]
        with tempfile.TemporaryDirectory() as tmp:
            return check_amxd(write_amxd(tmp, "g.amxd", device(boxes, lines)))

    def src(self):
        return box("src", "r ---sel", inlets=0, outlets=1)

    def test_unconnected_gate_control_warns(self):
        report = self.check(
            box("g", "gate 2", inlets=2, outlets=2),
            box("out", "print", inlets=1, outlets=0),
        )
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("gate: control inlet 0 is unconnected", report["warnings"][0])

    def test_connected_gate_control_is_clean(self):
        report = self.check(
            self.src(), box("g", "gate 2", inlets=2, outlets=2), cord("src", 0, "g", 0)
        )
        self.assertEqual(report["warnings"], [])

    def test_control_on_a_different_inlet_does_not_count(self):
        report = self.check(
            self.src(), box("g", "gate 2", inlets=2, outlets=2), cord("src", 0, "g", 1)
        )
        self.assertEqual(len(report["warnings"]), 1)

    def test_selector_initial_input_argument_is_a_default(self):
        report = self.check(box("s", "selector~ 2 1", inlets=3, outlets=1))
        self.assertEqual(report["warnings"], [])

    def test_selector_attribute_value_is_not_a_default(self):
        report = self.check(box("s", "selector~ 2 @ramptime 10", inlets=3, outlets=1))
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("selector~", report["warnings"][0])

    def test_connected_selector_is_clean(self):
        report = self.check(
            self.src(),
            box("s", "selector~ 2 @ramptime 10", inlets=3, outlets=1),
            cord("src", 0, "s", 0),
        )
        self.assertEqual(report["warnings"], [])


class CodeboxAndCliTests(unittest.TestCase):
    def test_codebox_presence_is_listed_as_info_only(self):
        codebox = box(
            "cb", None, maxclass="codebox", inlets=0, outlets=0, code="out1 = in1;"
        )
        empty = box("cb2", None, maxclass="codebox", inlets=0, outlets=0, code="  ")
        with tempfile.TemporaryDirectory() as tmp:
            report = check_amxd(write_amxd(tmp, "cb.amxd", device([codebox, empty])))
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(
            [(i["id"], i["code_present"]) for i in report["info"]],
            [("cb", True), ("cb2", False)],
        )

    def test_exit_status_warnings_zero_errors_nonzero(self):
        warn_only = device([box("s", "send loose", inlets=0, outlets=0)])
        broken = device(
            [box("a", "t b", inlets=1, outlets=1)], [cord("a", 0, "missing", 0)]
        )
        with tempfile.TemporaryDirectory() as tmp:
            warn_path = write_amxd(tmp, "warn.amxd", warn_only)
            broken_path = write_amxd(tmp, "broken.amxd", broken)
            code, out, _ = run_cli(["max", "amxd-check", str(warn_path)])
            self.assertEqual(code, 0)
            self.assertIn("warning:", out)
            self.assertIn("summary: 1 files, 0 errors, 1 warnings, 0 codeboxes", out)
            code, out, _ = run_cli(["max", "amxd-check", str(broken_path)])
            self.assertEqual(code, 1)
            self.assertIn("error:", out)

    def test_json_mode_and_continuing_past_unreadable_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = write_amxd(
                tmp, "good.amxd", device([box("s", "send loose", inlets=0, outlets=0)])
            )
            bad = Path(tmp) / "bad.amxd"
            bad.write_bytes(b"nope")
            code, out, _ = run_cli(["max", "amxd-check", "--json", str(bad), str(good)])
            self.assertEqual(code, 1)
            report = json.loads(out)
            self.assertEqual(
                report["summary"],
                {"files": 2, "errors": 1, "warnings": 1, "codeboxes": 0},
            )
            self.assertTrue(
                report["files"][0]["errors"][0].startswith("unreadable AMXD")
            )
            self.assertEqual(len(report["files"][1]["warnings"]), 1)

    def test_paths_are_required(self):
        with self.assertRaises(SystemExit):
            run_cli(["max", "amxd-check"])


class GenNamespaceTest(unittest.TestCase):
    def test_gen_local_send_names_are_not_reported(self):
        gen = device([box("s1", "send transport")])["patcher"]
        gen["classnamespace"] = "dsp.gen"
        patch = device([box("g", "gen~", patcher=gen)])
        with tempfile.TemporaryDirectory() as directory:
            result = check_amxd(write_amxd(directory, "g.amxd", patch))
        self.assertEqual(result["warnings"], [])


if __name__ == "__main__":
    unittest.main()
