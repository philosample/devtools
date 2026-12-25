import contextlib
import copy
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools.cli import main

VOL = {
    "parameter_longname": "Volume",
    "parameter_shortname": "Vol",
    "parameter_type": 0,
    "parameter_mmin": 0,
    "parameter_mmax": 127,
    "parameter_initial": [64],
    "parameter_initial_enable": 1,
    "parameter_order": 2,
    "parameter_unitstyle": 0,
}
MODE = {
    "parameter_longname": "Mode",
    "parameter_shortname": "Mode",
    "parameter_type": 2,
    "parameter_enum": ["a", "b"],
    "parameter_initial": [0],
    "parameter_initial_enable": 1,
    "parameter_order": 1,
}


def obj(box_id, text=None, maxclass="newobj", varname=None, valueof=None, x=0):
    row = {
        "id": box_id,
        "maxclass": maxclass,
        "numinlets": 2,
        "numoutlets": 2,
        "patching_rect": [x, 0, 80, 22],
    }
    if text is not None:
        row["text"] = text
    if varname is not None:
        row["varname"] = varname
    if valueof is not None:
        row["parameter_enable"] = 1
        row["saved_attribute_attributes"] = {"valueof": copy.deepcopy(valueof)}
    return {"box": row}


def nested(box_id, text, boxes, lines=()):
    return {
        "box": {
            "id": box_id,
            "maxclass": "newobj",
            "text": text,
            "numinlets": 1,
            "numoutlets": 1,
            "patching_rect": [0, 100, 80, 22],
            "patcher": {"boxes": list(boxes), "lines": list(lines)},
        }
    }


def cord(src, src_outlet, dst, dst_inlet):
    return {"patchline": {"source": [src, src_outlet], "destination": [dst, dst_inlet]}}


def device(boxes, lines=()):
    return {"patcher": {"boxes": list(boxes), "lines": list(lines)}}


def amxd(patch) -> bytes:
    """Wrap a synthetic patch as an AMXD ptch payload (same layout as test_max_amxd_check)."""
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


def fixture():
    """Root has a param dial, a param menu, two plain objects, and a nested patcher."""
    return device(
        [
            obj("obj-1", "live.dial", varname="vol", valueof=VOL),
            obj("obj-2", "prepend set"),
            obj("obj-3", "route note", varname="router"),
            obj("obj-4", maxclass="live.menu", valueof=MODE),
            nested("obj-5", "p inner", [obj("obj-6", "print inner")]),
        ],
        [
            cord("obj-1", 0, "obj-2", 0),
            cord("obj-2", 0, "obj-3", 0),
            cord("obj-4", 0, "obj-3", 1),
        ],
    )


class MaxQueryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write(self, name, value):
        path = self.dir / name
        if isinstance(value, bytes):
            path.write_bytes(value)
        else:
            path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["max", "query", *map(str, argv)])
        return code, out.getvalue().splitlines(), err.getvalue()


class ObjectQueryTests(MaxQueryTests):
    def setUp(self):
        super().setUp()
        self.path = self.write("device.maxpat", fixture())

    def test_class_filter_reports_path_id_class_text_and_name(self):
        code, lines, _ = self.run_cli(self.path, "--class", "prepend")
        self.assertEqual(code, 0)
        self.assertEqual(
            lines, ['root id=obj-2 class=prepend text="prepend set" name=-']
        )

    def test_text_filter_searches_inline_subpatchers(self):
        code, lines, _ = self.run_cli(self.path, "--text", "^print")
        self.assertEqual(code, 0)
        self.assertEqual(
            lines, ['root/p inner id=obj-6 class=print text="print inner" name=-']
        )

    def test_name_filter_matches_scripting_name_and_parameter_names(self):
        code, lines, _ = self.run_cli(self.path, "--name", "^router$")
        self.assertEqual(code, 0)
        self.assertEqual(
            lines, ['root id=obj-3 class=route text="route note" name=router']
        )
        code, lines, _ = self.run_cli(self.path, "--name", "^Vol")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertIn("id=obj-1 class=live.dial", lines[0])

    def test_filters_combine_and_no_match_exits_one(self):
        code, lines, _ = self.run_cli(
            self.path, "--class", "route", "--text", "^prepend"
        )
        self.assertEqual(code, 1)
        self.assertEqual(lines, [])

    def test_json_output_carries_results_and_count(self):
        code, lines, _ = self.run_cli(self.path, "--json", "--class", "prepend")
        self.assertEqual(code, 0)
        payload = json.loads("\n".join(lines))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["more"], 0)
        self.assertEqual(payload["results"][0]["id"], "obj-2")
        self.assertEqual(payload["results"][0]["path"], "root")

    def test_limit_prints_a_more_line(self):
        code, lines, _ = self.run_cli(self.path, "--text", ".", "--limit", "2")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[-1], "3 more")

    def test_amxd_wrapper_is_read_like_maxpat(self):
        amxd_path = self.write("device.amxd", amxd(fixture()))
        code, lines, _ = self.run_cli(amxd_path, "--class", "prepend")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)

    def test_unreadable_or_invalid_regex_exits_two(self):
        bad = self.write("bad.maxpat", b"not json")
        code, _, err = self.run_cli(bad, "--class", "x")
        self.assertEqual(code, 2)
        self.assertIn("patch payload", err)
        code, _, _ = self.run_cli(self.dir / "missing.maxpat", "--class", "x")
        self.assertEqual(code, 2)
        code, _, _ = self.run_cli(self.path, "--text", "(")
        self.assertEqual(code, 2)


class CordQueryTests(MaxQueryTests):
    def setUp(self):
        super().setUp()
        self.path = self.write("device.maxpat", fixture())

    def test_cords_into_and_out_of_one_object_by_id(self):
        code, lines, _ = self.run_cli(self.path, "--cords", "obj-2")
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            [
                'out outlet 0 -> inlet 0 of id=obj-3 class=route text="route note" name=router',
                'in inlet 0 <- outlet 0 of id=obj-1 class=live.dial text="live.dial" name=vol',
            ],
        )

    def test_cords_resolve_a_scripting_name(self):
        code, lines, _ = self.run_cli(self.path, "--cords", "router")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.startswith("in inlet") for line in lines))
        self.assertTrue(
            any("outlet 0 of id=obj-4 class=live.menu" in line for line in lines)
        )

    def test_object_without_cords_and_unknown_object_exit_one(self):
        code, lines, err = self.run_cli(self.path, "--cords", "obj-5")
        self.assertEqual(code, 1)
        self.assertEqual(lines, [])
        self.assertIn("no cords", err)
        code, _, err = self.run_cli(self.path, "--cords", "nosuch")
        self.assertEqual(code, 1)
        self.assertIn("no object", err)

    def test_ambiguous_name_lists_every_candidate_and_exits_two(self):
        path = self.write(
            "dup.maxpat",
            device(
                [
                    obj("obj-1", "loadbang", varname="dup"),
                    nested("obj-9", "p sub", [obj("obj-9", "print", varname="dup")]),
                ]
            ),
        )
        code, lines, err = self.run_cli(path, "--cords", "dup")
        self.assertEqual(code, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(any(line.startswith("root id=obj-1") for line in lines))
        self.assertTrue(any(line.startswith("root/p sub id=obj-9") for line in lines))
        self.assertIn("ambiguous", err)

    def test_object_filters_do_not_combine_with_cords(self):
        code, _, _ = self.run_cli(self.path, "--cords", "obj-2", "--class", "route")
        self.assertEqual(code, 2)


class ParamQueryTests(MaxQueryTests):
    def test_params_follow_parameter_order_and_ties_stay_in_file_order(self):
        def param(box_id, long_name, order=None):
            values = {
                "parameter_longname": long_name,
                "parameter_shortname": long_name[:3],
                "parameter_type": 0,
                "parameter_mmin": 0,
                "parameter_mmax": 1,
                "parameter_initial": [0],
                "parameter_initial_enable": 1,
            }
            if order is not None:
                values["parameter_order"] = order
            return obj(box_id, maxclass="live.dial", valueof=values)

        path = self.write(
            "order.maxpat",
            device(
                [
                    param("a", "Alpha", order=3),
                    param("b", "Beta", order=1),
                    param("c", "Gamma"),
                    param("d", "Delta", order=1),
                ]
            ),
        )
        code, lines, _ = self.run_cli(path, "--params")
        self.assertEqual(code, 0)
        names = [line.split(" name=")[1].split()[0] for line in lines]
        self.assertEqual(names, ["Beta", "Delta", "Alpha", "Gamma"])

    def test_param_line_shows_range_choices_initial_and_unit_style(self):
        path = self.write("device.maxpat", fixture())
        code, lines, _ = self.run_cli(path, "--params")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 2)
        self.assertIn("name=Mode", lines[0])
        self.assertIn("type=enum", lines[0])
        self.assertIn("choices=[a | b]", lines[0])
        self.assertIn("name=Volume", lines[1])
        self.assertIn("type=float", lines[1])
        self.assertIn("range=0..127", lines[1])
        self.assertIn("initial=64", lines[1])
        self.assertIn("unit=0", lines[1])

    def test_name_filter_applies_to_params(self):
        path = self.write("device.maxpat", fixture())
        code, lines, _ = self.run_cli(path, "--params", "--name", "^Vol")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertIn("name=Volume", lines[0])


class DiffQueryTests(MaxQueryTests):
    def setUp(self):
        super().setUp()
        self.old = self.write("old.maxpat", fixture())

    def changed_device(self, layout_only=False):
        patch = fixture()
        boxes = patch["patcher"]["boxes"]
        lines = patch["patcher"]["lines"]
        if layout_only:
            boxes[0]["box"]["patching_rect"] = [300, 40, 80, 22]
            return patch
        boxes[1]["box"]["text"] = "prepend get"
        boxes[0]["box"]["patching_rect"] = [300, 40, 80, 22]
        boxes[0]["box"]["saved_attribute_attributes"]["valueof"]["parameter_mmax"] = 100
        lines.pop()  # drop obj-4 -> obj-3
        boxes.append(obj("obj-7", "loadbang"))
        return patch

    def test_same_device_reports_same_and_exits_zero(self):
        code, lines, _ = self.run_cli(self.old, "--diff", self.old)
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["same"])

    def test_changed_objects_cords_and_params_are_reported(self):
        new = self.write("new.maxpat", self.changed_device())
        code, lines, _ = self.run_cli(self.old, "--diff", new)
        self.assertEqual(code, 1)
        self.assertIn(
            '~ object root id=obj-2 class=prepend: text "prepend set" -> "prepend get"',
            lines,
        )
        self.assertIn(
            '+ object root id=obj-7 class=loadbang text="loadbang" name=-', lines
        )
        self.assertIn("- cord root obj-4:0 -> obj-3:1", lines)
        self.assertIn("~ param Volume: mmax 127 -> 100", lines)
        self.assertFalse(any("id=obj-1" in line for line in lines))

    def test_position_only_change_is_ignored_unless_layout_is_requested(self):
        moved = self.write("moved.maxpat", self.changed_device(layout_only=True))
        code, lines, _ = self.run_cli(self.old, "--diff", moved)
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["same except layout (1)"])
        code, lines, _ = self.run_cli(self.old, "--diff", moved, "--layout")
        self.assertEqual(code, 1)
        self.assertEqual(
            lines,
            [
                "~ object root id=obj-1 class=live.dial: patching_rect [0, 0, 80, 22] -> [300, 40, 80, 22]"
            ],
        )

    def test_diff_json_and_limit(self):
        new = self.write("new.maxpat", self.changed_device())
        code, lines, _ = self.run_cli(self.old, "--diff", new, "--json")
        self.assertEqual(code, 1)
        payload = json.loads("\n".join(lines))
        self.assertGreaterEqual(payload["count"], 4)
        code, lines, _ = self.run_cli(self.old, "--diff", new, "--limit", "1")
        self.assertEqual(code, 1)
        self.assertTrue(lines[-1].endswith(" more"))

    def test_unreadable_other_device_exits_two(self):
        bad = self.write("bad.maxpat", b"{")
        code, _, _ = self.run_cli(self.old, "--diff", bad)
        self.assertEqual(code, 2)

    def test_diff_rejects_object_filters(self):
        code, _, _ = self.run_cli(self.old, "--diff", self.old, "--class", "route")
        self.assertEqual(code, 2)


def _chunk(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack(">I", 8 + len(payload)) + payload


def mxf_bytes(entries) -> bytes:
    """Build an mx@c archive from (name, bytes) pairs; the first entry is the root patch."""
    payload, records, offset = b"", [], 16
    for name, data in entries:
        fields = (
            _chunk(b"fnam", name.encode() + b"\0")
            + _chunk(b"of32", struct.pack(">I", offset))
            + _chunk(b"sz32", struct.pack(">I", len(data)))
        )
        records.append(_chunk(b"dire", fields))
        payload += data
        offset += len(data)
    boundary = 16 + len(payload)
    header = b"mx@c" + struct.pack(">III", 16, 0, boundary)
    return header + payload + _chunk(b"dlst", b"".join(records))


def amxd_wrap(body: bytes) -> bytes:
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


class DiffBlindSpotTests(MaxQueryTests):
    def setUp(self):
        super().setUp()
        self.old = self.write("old.maxpat", fixture())

    def diff(self, new_patch, *extra):
        new = self.write("new.maxpat", new_patch)
        return self.run_cli(self.old, "--diff", new, *extra)

    def test_parameter_exponent_and_invisible_changes_are_reported(self):
        for key in ("parameter_exponent", "parameter_invisible"):
            with self.subTest(key=key):
                patch = fixture()
                patch["patcher"]["boxes"][0]["box"]["saved_attribute_attributes"][
                    "valueof"
                ][key] = 1
                code, lines, _ = self.diff(patch)
                self.assertEqual(code, 1)
                self.assertIn(f"~ param Volume: {key[10:]} - -> 1", lines)

    def test_saved_attribute_beside_valueof_is_reported_on_a_parameter_box(self):
        patch = fixture()
        saved = patch["patcher"]["boxes"][0]["box"]["saved_attribute_attributes"]
        saved["textcolor"] = {"expression": "$x"}
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn(
            "~ object root id=obj-1 class=live.dial: "
            'saved_attribute_attributes.textcolor.expression - -> "$x"',
            lines,
        )

    def test_patcher_keys_are_compared_at_root_and_in_subpatchers(self):
        patch = fixture()
        patch["patcher"]["openinpresentation"] = 1
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn("~ patcher root: openinpresentation - -> 1", lines)

        patch = fixture()
        patch["patcher"]["boxes"][4]["box"]["patcher"]["openinpresentation"] = 1
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn("~ patcher root/p inner: openinpresentation - -> 1", lines)

    def test_patcher_rect_is_layout_and_ignored_unless_requested(self):
        patch = fixture()
        patch["patcher"]["rect"] = [1, 2, 300, 200]
        code, lines, _ = self.diff(patch)
        self.assertEqual((code, lines), (0, ["same except layout (1)"]))
        code, lines, _ = self.diff(patch, "--layout")
        self.assertEqual(code, 1)
        self.assertIn("~ patcher root: rect - -> [1, 2, 300, 200]", lines)

    def test_box_order_change_is_reported_per_patcher_and_ignores_layout_flag(self):
        patch = fixture()
        patch["patcher"]["boxes"].reverse()
        code, lines, _ = self.diff(patch)
        self.assertEqual((code, lines), (1, ["~ patcher root: box order changed"]))
        code, lines, _ = self.diff(patch, "--layout")
        self.assertEqual((code, lines), (1, ["~ patcher root: box order changed"]))

    def test_box_order_change_in_a_subpatcher_is_reported_by_its_path(self):
        def with_inner(order):
            return device([nested("obj-5", "p", [obj(i, f"print {i}") for i in order])])

        old = self.write("inner_old.maxpat", with_inner(["a", "b"]))
        new = self.write("inner_new.maxpat", with_inner(["b", "a"]))
        code, lines, _ = self.run_cli(old, "--diff", new)
        self.assertEqual((code, lines), (1, ["~ patcher root/p: box order changed"]))

    def test_adding_or_removing_a_box_is_not_an_order_change(self):
        patch = fixture()
        boxes = patch["patcher"]["boxes"]
        del boxes[1]  # obj-2
        boxes.insert(0, obj("obj-9", "loadbang"))
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn(
            '- object root id=obj-2 class=prepend text="prepend set" name=-', lines
        )
        self.assertTrue(
            any(line.startswith("+ object root id=obj-9") for line in lines)
        )
        self.assertFalse(any("box order changed" in line for line in lines))

    def test_cord_attributes_are_compared(self):
        patch = fixture()
        patch["patcher"]["lines"][0]["patchline"]["hidden"] = 1
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn("~ cord root obj-1:0 -> obj-2:0: hidden - -> 1", lines)

    def test_duplicate_ids_are_matched_by_occurrence(self):
        old = self.write("dup_old.maxpat", device([obj("d", "a"), obj("d", "b")]))
        new = self.write("dup_new.maxpat", device([obj("d", "a"), obj("d", "c")]))
        code, lines, _ = self.run_cli(old, "--diff", new)
        self.assertEqual(code, 1)
        self.assertEqual(lines, ['~ object root id=d class=c: text "b" -> "c"'])

    def test_objects_without_ids_are_compared(self):
        def bare(text):
            return {
                "box": {
                    "maxclass": "comment",
                    "text": text,
                    "patching_rect": [0, 0, 9, 9],
                }
            }

        old = self.write("bare_old.maxpat", device([bare("x")]))
        new = self.write("bare_new.maxpat", device([bare("y")]))
        code, lines, _ = self.run_cli(old, "--diff", new)
        self.assertEqual(code, 1)
        self.assertEqual(lines, ['~ object root id=- class=comment: text "x" -> "y"'])

    def test_top_level_keys_outside_patcher_are_compared(self):
        patch = fixture()
        patch["appversion"] = {"major": 9}
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn("~ document appversion.major: - -> 9", lines)

    def test_subpatcher_removal_and_addition_are_reported(self):
        patch = fixture()
        del patch["patcher"]["boxes"][4]
        code, lines, _ = self.diff(patch)
        self.assertEqual(code, 1)
        self.assertIn("- patcher root/p inner", lines)
        new = self.write("with_sub.maxpat", fixture())
        code, lines, _ = self.run_cli(self.write("no_sub.maxpat", patch), "--diff", new)
        self.assertEqual(code, 1)
        self.assertIn("+ patcher root/p inner", lines)

    def test_reserialized_file_is_same_content_with_bytes_differing(self):
        pretty = self.write("pretty.maxpat", fixture())
        pretty.write_text(json.dumps(fixture(), indent=4), encoding="utf-8")
        code, lines, _ = self.run_cli(self.old, "--diff", pretty)
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            ["same content; file bytes differ (dependencies compared: none)"],
        )


class AmxdDiffTests(MaxQueryTests):
    def archive(self, name, deps, root=None):
        root = root if root is not None else json.dumps(fixture()).encode()
        entries = [("device.json", root), *deps]
        return self.write(name, amxd_wrap(mxf_bytes(entries)))

    def test_identical_archives_are_same(self):
        old = self.archive("a.amxd", [("knob.js", b"A")])
        code, lines, _ = self.run_cli(old, "--diff", old)
        self.assertEqual((code, lines), (0, ["same"]))

    def test_dependency_content_change_is_reported_not_same(self):
        old = self.archive("a.amxd", [("knob.js", b"A")])
        new = self.archive("b.amxd", [("knob.js", b"B")])
        code, lines, _ = self.run_cli(old, "--diff", new)
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("~ dependency knob.js"), lines)

    def test_added_and_removed_dependencies_are_reported(self):
        old = self.archive("a.amxd", [("knob.js", b"A")])
        new = self.archive("b.amxd", [("knob.js", b"A"), ("extra.js", b"C")])
        code, lines, _ = self.run_cli(old, "--diff", new)
        self.assertEqual(code, 1)
        self.assertIn("+ dependency extra.js", lines)
        code, lines, _ = self.run_cli(new, "--diff", old)
        self.assertEqual(code, 1)
        self.assertIn("- dependency extra.js", lines)

    def test_same_graph_with_different_archive_bytes_is_not_plain_same(self):
        old = self.archive("a.amxd", [("knob.js", b"A")])
        new = self.archive(
            "b.amxd", [("knob.js", b"A")], root=json.dumps(fixture(), indent=4).encode()
        )
        code, lines, _ = self.run_cli(old, "--diff", new)
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            ["same content; file bytes differ (dependencies compared: knob.js)"],
        )


class PathFilterTests(MaxQueryTests):
    def setUp(self):
        super().setUp()
        self.path = self.write(
            "sub.maxpat",
            device(
                [
                    obj("obj-1", "loadbang", varname="dup"),
                    nested(
                        "obj-9",
                        "p sub",
                        [obj("obj-8", "print", varname="dup"), obj("obj-7", "trigger")],
                        [cord("obj-7", 0, "obj-8", 0)],
                    ),
                ]
            ),
        )

    def test_ambiguity_message_prints_a_path_command_per_candidate(self):
        code, _, err = self.run_cli(self.path, "--cords", "dup")
        self.assertEqual(code, 2)
        self.assertIn("--cords dup --path root", err)
        self.assertIn("--cords dup --path 'root/p sub'", err)
        self.assertIn("python3 -m codex_devtools max query", err)

    def test_path_selects_one_patcher_for_cords(self):
        code, lines, _ = self.run_cli(
            self.path, "--cords", "dup", "--path", "root/p sub"
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("in inlet 0 <- outlet 0 of id=obj-7"))

    def test_path_filters_object_listings(self):
        code, lines, _ = self.run_cli(
            self.path, "--class", "print", "--path", "root/p sub"
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            lines, ['root/p sub id=obj-8 class=print text="print" name=dup']
        )

    def test_unknown_path_exits_one_and_path_with_diff_exits_two(self):
        code, _, _ = self.run_cli(self.path, "--cords", "dup", "--path", "root/nope")
        self.assertEqual(code, 1)
        code, _, _ = self.run_cli(self.path, "--diff", self.path, "--path", "root")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
