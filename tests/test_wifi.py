# SPDX-License-Identifier: GPL-2.0-only
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kmodlab import diagnostics, project, runner, sdk, suite, usb, wifi


class WiFiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = project.Project(self.tmp, wifi.MODULE, wifi_lab=True)
        self.lines = ["KML_KERNEL 7", "KML_LOADED mac80211_hwsim", *wifi.MARKERS[:5],
                      *(f"1480 bytes from 192.0.2.1: seq={n} ttl=64 time=1.2 ms" for n in range(3)),
                      *wifi.MARKERS[5:], "KML_CHECKS_DONE"]

    def test_all_stages_and_replies_required(self):
        project.validate_log("\n".join(self.lines), "7", self.cfg, [wifi.MODULE])
        for idx in range(len(self.lines)):
            with self.subTest(idx=idx), self.assertRaises(RuntimeError):
                log = "\n".join(self.lines[:idx] + self.lines[idx+1:])
                project.validate_log(log, "7", self.cfg, [wifi.MODULE])

    def test_replayed_or_misplaced_replies(self):
        for lines in (self.lines + [wifi.MARKERS[0]], self.lines[::-1],
                      [self.lines[7]] + self.lines[:7] + self.lines[8:],
                      self.lines[:7] + [self.lines[8]] + self.lines[8:]):
            with self.assertRaises(RuntimeError):
                wifi.validate("\n".join(lines), "")

    def test_failure_evidence_and_report(self):
        log = "\n".join(self.lines[:6] + ["KML_FAIL wifi-dhcp"])
        (self.tmp / "serial.log").write_text(log)
        record = wifi.evidence(log, "no-dhcp")
        self.assertEqual(record["completed"][-1], "ASSOCIATED")
        self.assertEqual(record["reply_sequences"], [])
        status = dict(module=wifi.MODULE, action="wifi", status="failed", stage="boot",
                      wifi=record, error="wifi-dhcp")
        diagnostics.analyze(self.tmp, status)
        self.assertEqual(json.loads((self.tmp / "wifi.json").read_text()), record)
        self.assertIn("Simulated Wi-Fi", (self.tmp / "report.html").read_text())
        with self.assertRaisesRegex(RuntimeError, "wifi-dhcp"):
            project.validate_log(log, "7", self.cfg, [wifi.MODULE])
        with self.assertRaisesRegex(RuntimeError, "injected"):
            wifi.validate("\n".join(self.lines), "no-dhcp")

    def test_requires_kernel_support(self):
        with patch.object(sdk, "target_root", return_value=self.tmp):
            with self.assertRaisesRegex(RuntimeError, "MAC80211_HWSIM=m"):
                wifi.check_kernel("7")
            (self.tmp / "boot").mkdir()
            config = self.tmp / "boot/config-7"
            config.write_text("CONFIG_MAC80211_HWSIM=m\nCONFIG_NET_NS=y\nCONFIG_INET=y\nCONFIG_PACKET=y\n")
            wifi.check_kernel("7")

    def test_no_download_when_offline(self):
        with patch.object(sdk, "CACHE", self.tmp), patch.object(wifi, "TOOLS", self.tmp / "missing"), \
                patch.object(wifi, "prepare") as prepare, self.assertRaisesRegex(RuntimeError, "setup --wifi"):
            wifi.setup(True)
        prepare.assert_not_called()

    def test_no_hardware_or_project_build(self):
        cfg = project.Project(self.tmp, wifi.MODULE, wifi_lab=True, usb=usb.Options("1234:abcd"))
        with patch.object(sdk, "setup") as setup, self.assertRaisesRegex(ValueError, "isolated"):
            runner.run_one("wifi", cfg, self.tmp, None, True)
        setup.assert_not_called()

    def test_comparison_flags_injected_fault(self):
        key = ("", wifi.MODULE, "wifi", "7")
        old = {key: {"status": "passed", "wifi": {"fault": ""}}}
        new = {key: {"status": "failed", "wifi": {"fault": "no-dhcp"}}}
        change, = suite.differences(old, new)
        self.assertEqual(change["change"], "regressed")
        self.assertTrue(change["wifi_changed"])
