# SPDX-License-Identifier: GPL-2.0-only
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from kmodlab import diagnostics, ethernet, model, project, report, scaffold, usb

ROOT = Path(__file__).resolve().parents[1] / "examples/usbnet"
DEVICE = (ROOT / "device.toml").read_bytes()
CLEAN = model.parse(DEVICE)
LOSS = model.load(ROOT / "loss.toml")


class ModelTests(unittest.TestCase):
    def test_generated_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "demo-nic"
            config = scaffold.create(folder, "usbnet")
            self.assertEqual(project.parse(config).interface, "kml0")
            for scenario in ("device", "loss", "corrupt"):
                path = scenario + ".toml"
                self.assertEqual(model.load(folder / path), model.load(ROOT / path))

    def test_schema(self):
        for old, new in [
            (b"0x01, 0x82", b"0x81, 0x82"), (b"0x01, 0x82", b"1"),
            (b"frames = 5", b"frames = true"), (b"frames = 5", b"frames = 65"),
            (b"frames = 5", b"frames = 0"), (b"1400", b"1501"), (b"1400", b"67"),
            (b"128", b"59"), (b"128", b"1415"), (b"mac =", b"addr ="),
            (b"02:00", b"03:00"), (b"02:00", b"xx:00"), (b":01\"", b":02\""),
            (b"02:00:00:00:00:01", b"00:00:00:00:00:00"),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                model.parse(DEVICE.replace(old, new, 1))

    def test_no_mixed_modes_or_ambiguous_faults(self):
        for extra in (b"drop = true", b"runt = [0]", b"corrupt = [6]", b"drop = [2, 2]",
                      b"drop=[2]\nrunt=[2]", b"corrupt=[true]", b"[[step]]", b"[machine]",
                      b"[registers]", b"unknown = 1"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                model.parse(DEVICE + b"\n" + extra)

    def test_header_and_sequence(self):
        tx, rx, second = CLEAN.steps[:3]
        self.assertEqual(tx.endpoint, 1)
        self.assertEqual(rx.endpoint, 130)
        self.assertEqual(tx.data[:14], bytes.fromhex("02000000000202000000000188b5"))
        self.assertEqual(rx.data[:14], bytes.fromhex("02000000000102000000000288b5"))
        self.assertEqual(rx.data[14:], bytes(range(1, 115)))
        self.assertEqual(second.data[14:], bytes(range(2, 116)))

    def test_limits_and_wraparound(self):
        raw = DEVICE.replace(b"frames = 5", b"frames = 64").replace(b"128", b"1414")
        spec = model.parse(raw.replace(b"0x01, 0x82", b"0x83, 0x02"))
        self.assertEqual(len(spec.steps), 128)
        self.assertEqual(spec.steps[-1].endpoint, 131)
        self.assertEqual(spec.steps[-1].data[205:208], b"\xff\x00\x01")
        self.assertEqual(spec.network.expected()[:4], (64, 64, 90496, 90496))

    def test_faults_preserve_out_and_check_in(self):
        self.assertEqual(LOSS.steps[::2], CLEAN.steps[::2])
        self.assertEqual(LOSS.steps[3].data, b"")
        self.assertEqual(LOSS.steps[7].data, CLEAN.steps[7].data[:10])
        self.assertEqual(LOSS.network.expected(), (5, 3, 640, 384, 2, 1, 0, 0))
        bad = model.load(ROOT / "corrupt.toml").steps[-1].data
        self.assertEqual(bad[:-1], CLEAN.steps[-1].data[:-1])
        self.assertEqual(bad[-1] ^ CLEAN.steps[-1].data[-1], 1)

    def test_out_checks_payload_and_order(self):
        replay = model.Replay(CLEAN)
        replay.begin()
        with self.assertRaisesRegex(RuntimeError, "byte 14"):
            replay.transfer(1, 128, CLEAN.steps[2].data)
        self.assertEqual(replay.index, 0)


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(project.parse(ROOT / "kmodlab.toml"), usb=usb.Options(model=LOSS, replug=True))
        session = ("KML_USB_PRESENT f055:0007\nKML_USB_BOUND\nKML_NET_UP kml0 02:00:00:00:00:01 1400\n"
                   "KML_NET_STATS 5 3 640 384 2 1 0 0\nKML_LINK_CYCLE kml0\n")
        self.log = ("KML_KERNEL test\nKML_LOADED labeth\nKML_USB_READY\n" + session +
                    "KML_USB_REMOVE\nKML_NET_REMOVED kml0\nKML_USB_ABSENT\n" + session +
                    "KML_EXISTS /sys/class/net/kml0\nKML_CHECKS_DONE\n")

    def validate(self, serial):
        project.validate_log(serial, "test", self.config, ["labeth"])

    def test_replug_requires_two_complete_sessions(self):
        self.validate(self.log)
        for line in self.log.splitlines():
            with self.subTest(marker=line), self.assertRaises(RuntimeError):
                self.validate(self.log.replace(line, "", 1))

    def test_unexpected_counts_fail(self):
        for wrong in ("5 4", "5 2", "4 3"):
            with self.assertRaisesRegex(RuntimeError, "counter mismatch"):
                self.validate(self.log.replace("5 3", wrong, 1))
        with self.assertRaisesRegex(RuntimeError, "counter mismatch"):
            self.validate(self.log + "KML_NET_STATS 5 3 640 384 2 1 0 0\n")

    def test_matching_counters_cannot_hide_corruption(self):
        with self.assertRaisesRegex(RuntimeError, "frame 5 mismatch"):
            self.validate(self.log + "[ 3.14] KML_FAIL Ethernet frame 5 mismatch at byte 127\n")

    def test_partial_results(self):
        info = ethernet.evidence(LOSS.network, "kml0", self.log.split("KML_NET_STATS")[0])
        self.assertNotIn("counters", info["sessions"][0])
        self.assertFalse(info["sessions"][0]["link_down"])
        info["interface"] = "<script>"
        self.assertIn("&lt;script&gt;", report.ethernet(info))

    def test_regenerated_report(self):
        info = ethernet.evidence(LOSS.network, "kml0", self.log)
        self.assertEqual([s["removed"] for s in info["sessions"]], [True, False])
        self.assertTrue(all(s["counters_match"] for s in info["sessions"]))
        self.assertEqual(info["faults"]["runt"], [4])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            status = dict(module="labeth", action="test", stage="done", status="passed", ethernet=info)
            diagnostics.analyze(folder, status)
            self.assertEqual(json.loads((folder / "ethernet.json").read_text()), info)
            html = (folder / "report.html").read_text()
            self.assertIn("USB Ethernet", html)
            self.assertIn("drop #2", html)
            self.assertIn("Cycle 2", html)
