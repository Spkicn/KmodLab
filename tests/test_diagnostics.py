# SPDX-License-Identifier: GPL-2.0-only
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kmodlab import debugger, diagnostics, report
from kmodlab.project import Project, validate_log


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.ko = self.folder / "demo.ko"
        self.ko.write_bytes(b"fixture")
        self.status = {"module": "demo", "action": "test", "status": "failed", "stage": "boot",
                       "kernel": "7.0.0-48-generic", "sha256": hashlib.sha256(b"fixture").hexdigest()}

    def test_warning_with_source_location_fails_even_after_success_marker(self):
        project = Project(self.folder, "demo")
        text = ("KML_KERNEL 7\nKML_LOADED demo\nKML_CHECKS_DONE\n"
                "WARNING: demo.c:7 at callback+0x2/0x14 [demo], CPU#0: insmod/86")
        with self.assertRaisesRegex(RuntimeError, "WARNING: demo.c:7"):
            validate_log(text, "7", project, ["demo"])

    def test_crash_maps_only_matching_module_and_deduplicates(self):
        (self.folder / "serial.log").write_text(
            "Oops: test\nprobe+0x8/0x20 [demo]\nprobe+0x8/0x20 [demo]\nprobe+0x8/0x20 [other]\n")
        with patch("subprocess.check_output", side_effect=[
                "00000010 l F .init.text 00000020 probe\n", "/kmodlab/src/demo.c:25\n"]) as call:
            data = diagnostics.analyze(self.folder, self.status)
        self.assertEqual(len(data["frames"]), 1)
        self.assertEqual(data["frames"][0]["source"], "demo.c:25")
        self.assertEqual(call.call_args.args[0][-3:], ["-j", ".init.text", "0x18"])
        self.assertEqual(data["issues"][0]["line"], 1)

    def test_invalid_digest_blocks_source_mapping(self):
        self.ko.write_bytes(b"wrong binary")
        (self.folder / "gdb.log").write_text("KML_BREAK probe\n")
        with patch("subprocess.check_output") as call:
            data = diagnostics.analyze(self.folder, self.status)
        call.assert_not_called()
        self.assertIn("mismatch", data["symbol_warning"])
        self.assertIsNone(data["frames"][0]["source"])

    def test_out_of_range_and_ambiguous_symbols(self):
        with patch("subprocess.check_output", return_value="0 l F .text 04 x\n8 l F .text 04 x\n"):
            self.assertIsNone(diagnostics.symbols(self.ko)["x"])
        table = {"f": (".text", 16, 4)}
        self.assertIsNone(diagnostics.resolve(self.ko, table, "f", 4))
        self.assertIsNone(diagnostics.resolve(self.ko, table, "f", -1))

    def test_transfer_fields_and_legacy_records(self):
        record = "KML_URB 123 C Bi:1:002:1 -32 8\n"
        self.assertEqual(len(diagnostics.trace(record * 300)), 300)
        rows = diagnostics.trace("KML_URB 10 S Ci:1:002:0 s 64\n" + record)
        self.assertEqual(rows[0]["length"], 64)
        self.assertEqual(rows[1]["status"], "-32")
        self.assertFalse(diagnostics.trace("KML_URB 4 S Ci:1:002:0 s 64 payload"))

    def test_safe_standalone_report(self):
        self.status["error"] = "<script>unsafe</script>"
        (self.folder / "serial.log").write_text("KML_URB 123 C Bi:1:002:1 -32 8\nKML_FAIL <b>test</b>\n")
        diagnostics.analyze(self.folder, self.status)
        html = (self.folder / "report.html").read_text()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;b&gt;test&lt;/b&gt;", html)
        self.assertIn("1 completion with", html)
        self.assertIn("Content-Security-Policy", html)
        self.assertEqual(len((self.folder / "usb-trace.csv").read_text().splitlines()), 2)

    def test_warning_appears_once_before_kernel_checks(self):
        self.status.update(error="Guest failure: WARNING: <test>", instrumentation={"kasan": True})
        (self.folder / "serial.log").write_text("[  1.2] WARNING: <test>\n")
        diagnostics.analyze(self.folder, self.status)
        html = (self.folder / "report.html").read_text()
        self.assertEqual(html.count("WARNING: &lt;test&gt;"), 1)
        self.assertIn("serial.log line 1", html)
        self.assertIn("[  1.2]", html)
        self.assertLess(html.index("Failure details"), html.index("Kernel checks"))

    def test_matrix_links_and_regeneration(self):
        version = self.status["kernel"]
        (self.folder / version).mkdir()
        (self.folder / version / "status.json").write_text(json.dumps(self.status))
        matrix = {"status": "failed", "module": "demo", "requested": [version], "results": [self.status]}
        (self.folder / "matrix.json").write_text(json.dumps(matrix))
        with patch("builtins.print"):
            diagnostics.regenerate(self.folder)
        self.assertIn(version + "/report.html", (self.folder / "report.html").read_text())
        self.assertTrue((self.folder / version / "diagnostics.json").exists())
        self.status["kernel"] = "../escape"
        with self.assertRaises(ValueError):
            report.matrix(self.folder, matrix)

    def test_debugger_rejects_commands_and_matrices(self):
        for symbol in ("probe\ncontinue", "x+y", "*ptr", "probe;quit"):
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                debugger.validate(symbol, False, 1)
        with self.assertRaises(ValueError):
            debugger.validate("probe", False, 2)
        with self.assertRaises(ValueError):
            debugger.validate(None, True, 2)

    def test_session_requires_real_text_address(self):
        project = Project(self.folder, "demo", break_at="probe")
        with patch.object(debugger.sdk, "debugger", return_value=([], {})):
            session = debugger.Session(project, self.folder, self.folder, True)
        session.marker("KML_SECTION .text 0x0", None, 0)
        with self.assertRaisesRegex(RuntimeError, "text address"):
            session.commands()
        session.marker("KML_SECTION .text 0xffffffffc0400000", None, 0)
        self.assertIn("hbreak *probe", session.commands())
        self.assertIn("0xffffffffc0400000", session.commands())
