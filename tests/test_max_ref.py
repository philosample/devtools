import contextlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

from codex_devtools.cli import main
from codex_devtools.max_ref import candidate_refpage_dirs, resolve_refpages, run_ref

# Invented object names and invented prose; no vendor reference text.
ZORBL_XML = """<?xml version="1.0" encoding="utf-8"?>
<c74object name="zorbl" module="max" category="Test Category">
  <digest>SENTINEL-DIGEST-ZORBL</digest>
  <description>SENTINEL-PROSE-ZORBL</description>
  <inletlist>
    <inlet id="0" type="float">
      <digest>SENTINEL-INLET-DIGEST</digest>
      <description>SENTINEL-PROSE-INLET</description>
    </inlet>
    <inlet id="1" type="bang">
      <digest>bang digest</digest>
      <description>LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE LONGPROSE</description>
    </inlet>
  </inletlist>
  <outletlist>
    <outlet id="0" type="list"/>
    <outlet id="1" name="widget"/>
  </outletlist>
  <methodlist>
    <method name="frob">
      <arglist>
        <arg name="amount" optional="0" type="int"/>
        <arg name="label" optional="1" type="symbol"/>
      </arglist>
      <digest>frob digest</digest>
      <description>SENTINEL-PROSE-METHOD</description>
    </method>
    <method name="reset"/>
  </methodlist>
  <attributelist>
    <attribute name="depth" get="1" set="1" type="int" size="1">
      <digest>depth digest</digest>
      <description>SENTINEL-PROSE-ATTRIBUTE</description>
      <attributelist>
        <attribute name="default" get="1" set="1" type="int" size="1" value="4"/>
        <attribute name="label" get="1" set="1" type="symbol" size="1" value="Depth"/>
      </attributelist>
    </attribute>
    <attribute name="tint" get="1" set="1" type="symbol" size="1"/>
  </attributelist>
</c74object>
"""

FNORDPAD_XML = """<?xml version="1.0" encoding="utf-8"?>
<c74object name="fnordpad" module="m4l" category="Test Category">
  <digest>fnordpad digest</digest>
  <inletlist>
    <inlet id="0" type="list"><digest>in</digest></inlet>
  </inletlist>
  <outletlist>
    <outlet id="0" type="float"/>
  </outletlist>
  <attributelist>
    <attribute name="mode" get="1" set="1" type="symbol" size="1">
      <attributelist>
        <attribute name="default" get="1" set="1" type="symbol" size="1" value="quiet"/>
      </attributelist>
    </attribute>
  </attributelist>
</c74object>
"""


def make_refpages(tmp: Path) -> Path:
    refpages = tmp / "refpages"
    (refpages / "max-ref").mkdir(parents=True)
    (refpages / "m4l-ref").mkdir()
    (refpages / "max-ref" / "zorbl.maxref.xml").write_text(ZORBL_XML, encoding="utf-8")
    (refpages / "m4l-ref" / "fnordpad.maxref.xml").write_text(
        FNORDPAD_XML, encoding="utf-8"
    )
    return refpages


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class MaxRefTests(unittest.TestCase):
    def test_default_output_lists_ports_messages_and_attributes(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, out, err = run(["max", "ref", "zorbl", "--refpages", str(refpages)])
        self.assertEqual(code, 0, err)
        self.assertIn("inlets (2)", out)
        self.assertIn("  0  type=float", out)
        self.assertIn("  1  type=bang", out)
        self.assertIn("outlets (2)", out)
        self.assertIn("  1  type=- name=widget", out)
        self.assertIn("messages (2)", out)
        self.assertIn("  frob(amount:int, [label:symbol])", out)
        self.assertIn("  reset()", out)
        self.assertIn("attributes (2)", out)
        self.assertIn("  depth  type=int  default=4", out)
        self.assertIn("  tint  type=symbol  default=-", out)

    def test_default_output_has_no_descriptions(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            _, out, _ = run(["max", "ref", "zorbl", "--refpages", str(refpages)])
        self.assertNotIn("SENTINEL", out)
        self.assertNotIn("LONGPROSE", out)
        self.assertNotIn("digest", out)

    def test_section_prints_one_section_in_full_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, out, err = run(
                [
                    "max",
                    "ref",
                    "zorbl",
                    "--refpages",
                    str(refpages),
                    "--section",
                    "attributes",
                ]
            )
        self.assertEqual(code, 0, err)
        self.assertNotIn("inlets", out)
        self.assertNotIn("messages", out)
        self.assertIn("attributes (2)", out)
        self.assertIn("  depth", out)
        self.assertIn("    type=int size=1 get=1 set=1 default=4", out)
        self.assertIn("options: label=Depth", out)
        self.assertIn("digest: depth digest", out)
        self.assertIn("SENTINEL-PROSE-ATTRIBUTE", out)

    def test_full_section_truncates_long_descriptions(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, out, _ = run(
                [
                    "max",
                    "ref",
                    "zorbl",
                    "--refpages",
                    str(refpages),
                    "--section",
                    "inlets",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("SENTINEL-PROSE-INLET", out)
        self.assertLess(out.count("LONGPROSE"), 40)
        self.assertIn("...", out)

    def test_object_in_m4l_ref_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, out, err = run(
                ["max", "ref", "fnordpad", "--refpages", str(refpages)]
            )
        self.assertEqual(code, 0, err)
        self.assertIn("fnordpad  module=m4l", out)
        self.assertIn("  0  type=float", out)
        self.assertIn("  mode  type=symbol  default=quiet", out)

    def test_unknown_object_exits_one_with_near_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, out, err = run(["max", "ref", "zorbil", "--refpages", str(refpages)])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("unknown object 'zorbil'", err)
        self.assertIn("zorbl", err)

    def test_path_like_object_name_is_unknown_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, _, err = run(
                ["max", "ref", "../max-ref/zorbl", "--refpages", str(refpages)]
            )
        self.assertEqual(code, 1)
        self.assertIn("unknown object", err)

    def test_explicit_refpages_without_reference_folders_exits_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "nothing"
            empty.mkdir()
            code, out, err = run(["max", "ref", "zorbl", "--refpages", str(empty)])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("no reference folder found", err)

    def test_default_search_without_any_application_exits_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = run_ref("zorbl", None, None, apps_root=Path(tmp))
        self.assertEqual(code, 2)
        self.assertIn("no reference folder found", err.getvalue())

    def test_default_search_prefers_standalone_max_then_live_bundled_max(self):
        with tempfile.TemporaryDirectory() as tmp:
            apps = Path(tmp)
            live = apps / "Ableton Live 12 Beta.app/Contents/App-Resources/Max/Max.app"
            live_refs = live / "Contents/Resources/C74/docs/refpages"
            (live_refs / "max-ref").mkdir(parents=True)
            standalone = apps / "Max.app/Contents/Resources/C74/docs/refpages"
            (standalone / "m4l-ref").mkdir(parents=True)

            found = resolve_refpages(None, apps_root=apps)
            self.assertEqual(found, standalone)
            self.assertEqual(candidate_refpage_dirs(apps)[0], standalone)

            shutil.rmtree(apps / "Max.app")
            self.assertEqual(resolve_refpages(None, apps_root=apps), live_refs)

    def test_missing_object_in_present_folders_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            code, _, err = run(
                ["max", "ref", "quuxnotthere", "--refpages", str(refpages)]
            )
        self.assertEqual(code, 1)
        self.assertIn("unknown object 'quuxnotthere'", err)

    def test_malformed_reference_page_exits_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            (refpages / "max-ref" / "broken.maxref.xml").write_text(
                "<c74object", encoding="utf-8"
            )
            code, _, err = run(["max", "ref", "broken", "--refpages", str(refpages)])
        self.assertEqual(code, 2)
        self.assertIn("error:", err)

    def test_invalid_section_is_rejected_by_parser(self):
        with tempfile.TemporaryDirectory() as tmp:
            refpages = make_refpages(Path(tmp))
            with self.assertRaises(SystemExit) as raised:
                run(
                    [
                        "max",
                        "ref",
                        "zorbl",
                        "--refpages",
                        str(refpages),
                        "--section",
                        "bogus",
                    ]
                )
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
