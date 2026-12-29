# SPDX-License-Identifier: GPL-2.0-only
import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from kmodlab import diagnostics, report

ROOT = Path(__file__).resolve().parents[1]


def records(count, start=0):
    lines = []
    for index in range(start, start + count):
        event = "S" if index % 2 == 0 else "C"
        lines.append(f"KML_URB {1000 + index} {event} Bi:1:002:1 0 8\n")
    return "".join(lines)


def framed(body, count, overflow=0, *, limit=report.USB_TRACE_LIMIT,
           begin=True, end=True, end_count=None):
    text = ""
    if begin:
        text += f"KML_TRACE_BEGIN {count} {limit} {overflow}\n"
    text += body
    if end:
        text += f"KML_TRACE_END {count if end_count is None else end_count} {limit} {overflow}\n"
    return text


class TraceLimitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.ko = self.folder / "demo.ko"
        self.ko.write_bytes(b"fixture")
        self.status = {"module": "demo", "action": "test", "status": "failed", "stage": "boot",
                       "kernel": "7.0.0-48-generic",
                       "sha256": hashlib.sha256(b"fixture").hexdigest()}

    def analyze(self, text, status=None):
        (self.folder / "serial.log").write_text(text)
        return diagnostics.analyze(self.folder, status or self.status)

    def csv_rows(self):
        with (self.folder / "usb-trace.csv").open(newline="") as stream:
            return list(csv.DictReader(stream))

    def test_old_boundaries_do_not_imply_a_capture_limit(self):
        for count in (255, 256, 257):
            with self.subTest(count=count):
                capture = diagnostics.trace_details(records(count))
                self.assertEqual(len(capture["rows"]), count)
                self.assertFalse(capture["reached"])
                self.assertFalse(capture["truncated"])
                self.assertFalse(capture["incomplete"])
                evidence = self.analyze(records(count))
                self.assertEqual(evidence["usb_records"], count)
                self.assertFalse(evidence["usb_limit_reached"])
                self.assertFalse(evidence["usb_truncated"])
                self.assertFalse(evidence["usb_incomplete"])
                self.assertEqual(len(self.csv_rows()), count)
                self.assertEqual(len((self.folder / "usb-trace.csv").read_text().splitlines()),
                                 count + 1)
                html = (self.folder / "report.html").read_text()
                self.assertIn(f"usbmon events ({count})", html)
                self.assertNotIn("Capture is truncated", html)
                self.assertNotIn("reached without an overflow record", html)

    def test_thousands_of_records_reach_diagnostics_csv_and_html(self):
        evidence = self.analyze(records(5000))
        self.assertEqual(evidence["usb_records"], 5000)
        self.assertEqual(evidence["usb_captured"], 5000)
        self.assertFalse(evidence["usb_limit_reached"])
        self.assertFalse(evidence["usb_truncated"])
        rows = self.csv_rows()
        self.assertEqual(len(rows), 5000)
        self.assertEqual(rows[-1]["time_us"], "5999")
        html = (self.folder / "report.html").read_text()
        self.assertIn("usbmon events (5000)", html)
        self.assertIn("<td>5999</td>", html)
        saved = json.loads((self.folder / "diagnostics.json").read_text())
        self.assertEqual(saved["usb_records"], 5000)

    def test_exact_limit_is_reached_but_not_truncated(self):
        self.assertFalse(diagnostics.trace_details(records(8191))["reached"])
        text = framed(records(8192), 8192)
        capture = diagnostics.trace_details(text)
        self.assertEqual(len(capture["rows"]), 8192)
        self.assertEqual(capture["captured"], 8192)
        self.assertTrue(capture["reached"])
        self.assertFalse(capture["truncated"])
        self.assertFalse(capture["incomplete"])
        evidence = self.analyze(text)
        self.assertEqual(evidence["usb_records"], 8192)
        self.assertTrue(evidence["usb_limit_reached"])
        self.assertFalse(evidence["usb_truncated"])
        self.assertFalse(evidence["usb_incomplete"])
        self.assertEqual(len(self.csv_rows()), 8192)
        html = (self.folder / "report.html").read_text()
        self.assertIn("Capture limit 8192 reached without an overflow record.", html)
        self.assertNotIn("Capture is truncated", html)

    def test_overflow_after_the_limit_is_truncation(self):
        text = framed(records(8192), 8192, overflow=1)
        capture = diagnostics.trace_details(text)
        self.assertEqual(len(capture["rows"]), 8192)
        self.assertTrue(capture["reached"])
        self.assertTrue(capture["truncated"])
        self.assertFalse(capture["incomplete"])
        evidence = self.analyze(text)
        self.assertTrue(evidence["usb_limit_reached"])
        self.assertTrue(evidence["usb_truncated"])
        self.assertTrue(evidence["usb_incomplete"] is False)
        self.assertEqual(len(self.csv_rows()), 8192)
        html = (self.folder / "report.html").read_text()
        self.assertIn("Capture is truncated at 8192 events; later events were omitted.", html)
        self.assertIn("Summary counts cover only the recorded rows.", html)

    def test_unframed_extra_record_is_counted_as_dropped(self):
        capture = diagnostics.trace_details(records(8193))
        self.assertEqual(len(capture["rows"]), 8192)
        self.assertEqual(capture["captured"], 8193)
        self.assertEqual(capture["extra"], 1)
        self.assertTrue(capture["reached"])
        self.assertTrue(capture["truncated"])
        self.assertFalse(capture["incomplete"])

    def test_incomplete_serial_output_is_not_a_truncated_capture(self):
        text = "KML_TRACE_BEGIN 10 8192 0\n" + records(4)
        capture = diagnostics.trace_details(text)
        self.assertEqual(len(capture["rows"]), 4)
        self.assertEqual(capture["captured"], 10)
        self.assertFalse(capture["reached"])
        self.assertFalse(capture["truncated"])
        self.assertTrue(capture["incomplete"])
        evidence = self.analyze(text)
        self.assertTrue(evidence["usb_incomplete"])
        self.assertFalse(evidence["usb_truncated"])
        self.assertEqual(len(self.csv_rows()), 4)
        html = (self.folder / "report.html").read_text()
        self.assertIn("Trace output is incomplete: the guest captured 10 events, but 4 were received.", html)
        mismatched = framed(records(4), 4, end_count=5)
        capture = diagnostics.trace_details(mismatched)
        self.assertTrue(capture["incomplete"])
        self.assertFalse(capture["truncated"])

    def test_end_before_begin_is_not_a_complete_capture(self):
        text = ("KML_TRACE_END 1 8192 0\nKML_TRACE_BEGIN 1 8192 0\n"
                + records(1))
        capture = diagnostics.trace_details(text)
        self.assertTrue(capture["incomplete"])
        self.assertFalse(capture["truncated"])
        self.assertEqual(capture["rows"], [])

    def test_duplicate_frames_are_incomplete(self):
        begin = f"KML_TRACE_BEGIN 1 {report.USB_TRACE_LIMIT} 0\n"
        end = f"KML_TRACE_END 1 {report.USB_TRACE_LIMIT} 0\n"
        valid = framed(records(1), 1)
        for text in (begin + valid, valid + end):
            with self.subTest(text=text):
                capture = diagnostics.trace_details(text)
                self.assertTrue(capture["incomplete"])
                self.assertEqual(len(capture["rows"]), 1)

    def test_records_outside_the_frame_invalidate_the_capture(self):
        valid = framed(records(1), 1)
        for text in (records(1, start=5) + valid, valid + records(1, start=5)):
            with self.subTest(text=text):
                capture = diagnostics.trace_details(text)
                self.assertTrue(capture["incomplete"])
                self.assertEqual([row["time_us"] for row in capture["rows"]], [1000])

    def test_malformed_trace_markers_are_incomplete(self):
        for text in ("KML_TRACE_BEGIN 1 8192\n" + records(1) + framed("", 1),
                     framed(records(1), 1) + "KML_TRACE_END 1 8192\n",
                     framed(records(1), 1) + "KML_TRACE_BOGUS\n"):
            with self.subTest(text=text):
                self.assertTrue(diagnostics.trace_details(text)["incomplete"])
        complete = diagnostics.trace_details(framed(records(1), 1) + "KML_TRACE_DONE\n")
        self.assertFalse(complete["incomplete"])
        self.assertEqual(len(complete["rows"]), 1)

    def test_malformed_urb_lines_are_incomplete(self):
        damaged = "KML_URB 9 S Ci:1:002:0 s\n"
        capture = diagnostics.trace_details(framed(records(1) + damaged, 2))
        self.assertEqual(len(capture["rows"]), 1)
        self.assertTrue(capture["incomplete"])
        legacy = diagnostics.trace_details(damaged + records(1))
        self.assertEqual(len(legacy["rows"]), 1)
        self.assertTrue(legacy["incomplete"])
        self.assertFalse(legacy["truncated"])

    def test_zero_row_incomplete_capture_is_rendered(self):
        evidence = self.analyze(framed("", 2))
        self.assertEqual(evidence["usb_records"], 0)
        self.assertTrue(evidence["usb_incomplete"])
        self.assertFalse((self.folder / "usb-trace.csv").exists())
        html = (self.folder / "report.html").read_text()
        self.assertIn("USB transfers", html)
        self.assertIn("Trace output is incomplete: the guest captured 2 events, "
                      "but 0 were received.", html)

    def test_no_records_removes_stale_csv_and_omits_section(self):
        (self.folder / "usb-trace.csv").write_text("stale")
        evidence = self.analyze(framed("", 0) + "KML_TRACE_DONE\n")
        self.assertEqual(evidence["usb_records"], 0)
        self.assertFalse(evidence["usb_limit_reached"])
        self.assertFalse(evidence["usb_truncated"])
        self.assertFalse(evidence["usb_incomplete"])
        self.assertFalse((self.folder / "usb-trace.csv").exists())
        html = (self.folder / "report.html").read_text()
        self.assertNotIn("USB transfers", html)
        self.assertIn("KML_TRACE_DONE", evidence["events"])
        self.assertFalse(any(event.startswith("KML_TRACE_BEGIN") for event in evidence["events"]))

    def test_legacy_records_without_frames_remain_readable(self):
        text = ("KML_URB 10 S Ci:1:002:0 s 64\n"
                "KML_URB 11 C Ii:1:002:1 -115:2048 4\n")
        rows = diagnostics.trace(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["status"], "s")
        self.assertEqual(rows[0]["length"], 64)
        self.assertEqual(rows[1]["status"], "-115:2048")
        capture = diagnostics.trace_details(records(256))
        self.assertEqual(len(capture["rows"]), 256)
        self.assertFalse(capture["reached"])
        self.assertFalse(capture["truncated"])
        self.assertFalse(capture["incomplete"])

    def test_guest_and_host_share_the_limit_contract(self):
        script = (ROOT / "kmodlab" / "init.sh").read_text()
        self.assertIn("trace_limit=8192", script)
        self.assertIn("KML_TRACE_BEGIN $count $trace_limit $overflow", script)
        self.assertIn("KML_TRACE_END $count $trace_limit $overflow", script)
        self.assertNotIn("NR <= 256", script)
        self.assertEqual(diagnostics.TRACE_LIMIT, report.USB_TRACE_LIMIT)

    def test_large_protocol_only_limits_html_display(self):
        total = report.PROTOCOL_DISPLAY_LIMIT + 3
        transfers = [{"cycle": 1, "step": index + 1, "label": f"transfer-{index + 1}",
                      "endpoint": "0x01", "direction": "OUT", "requested": 0,
                      "bytes": 0, "result": "ok"} for index in range(total)]
        data = {"model": "large", "id": "1234:5678", "cycles": 1, "transfers": transfers,
                "clear_halt": [], "error": ""}
        html = report.protocol(data)
        self.assertEqual(len(data["transfers"]), total)
        self.assertIn(f"{total} matched transfers", html)
        self.assertIn(f"HTML display is limited to the first {report.PROTOCOL_DISPLAY_LIMIT} "
                      f"of {total} matched transfers.", html)
        self.assertIn("protocol.json keeps the complete transcript.", html)
        self.assertIn("transfer-1<", html)
        self.assertIn(f"transfer-{report.PROTOCOL_DISPLAY_LIMIT}<", html)
        self.assertNotIn(f"transfer-{report.PROTOCOL_DISPLAY_LIMIT + 1}<", html)
        self.assertEqual(html.count("transfer-"), report.PROTOCOL_DISPLAY_LIMIT)

    def test_exact_protocol_display_limit_has_no_notice(self):
        total = report.PROTOCOL_DISPLAY_LIMIT
        transfers = [{"cycle": 1, "step": index + 1, "label": f"row-{index + 1}",
                      "endpoint": "0x01", "direction": "OUT", "requested": 0,
                      "bytes": 0, "result": "ok"} for index in range(total)]
        data = {"model": "edge", "id": "1234:5678", "cycles": 1, "transfers": transfers,
                "clear_halt": [], "error": ""}
        html = report.protocol(data)
        self.assertNotIn("display-limit", html)
        self.assertEqual(html.count("row-"), total)

    def test_protocol_summary_stays_complete_when_html_is_limited(self):
        total = report.PROTOCOL_DISPLAY_LIMIT + 1
        replay = {"model": "large", "id": "1234:5678", "cycles": 1,
                  "transfers": [{"cycle": 1, "step": index + 1, "label": f"step-{index + 1}",
                                 "endpoint": "0x01", "direction": "OUT", "requested": 0,
                                 "bytes": 0, "result": "ok"} for index in range(total)],
                  "clear_halt": [], "error": ""}
        self.status["protocol"] = replay
        evidence = self.analyze("")
        self.assertEqual(evidence["protocol"]["matched"], total)
        saved = json.loads((self.folder / "diagnostics.json").read_text())
        self.assertEqual(saved["protocol"]["matched"], total)
        html = (self.folder / "report.html").read_text()
        self.assertIn(f"HTML display is limited to the first {report.PROTOCOL_DISPLAY_LIMIT} "
                      f"of {total} matched transfers.", html)
        self.assertEqual(len(replay["transfers"]), total)


if __name__ == "__main__":
    unittest.main()
