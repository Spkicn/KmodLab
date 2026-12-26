# SPDX-License-Identifier: GPL-2.0-only
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from examples.wifi import peer
from kmodlab import diagnostics, project, station, suite, usb, wifi


class StationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.tmp / "station.local.toml"
        self.fields = dict(ssid="Test Network", bssid="02:00:00:00:00:A1", frequency=2412,
                           peer="192.168.88.2", security="open")
        self.opts = usb.Options("1234:abcd", require_bound=True)
        self.cfg = project.Project(self.tmp, "demo", station=self.profile(), usb=self.opts,
                                   throughput=True, min_mbps=1)
        self.lines = ["KML_KERNEL 7", "KML_LOADED demo", *self.opts.markers(),
                      *wifi.USB_MARKERS[:4], "KML_ECHO 0", "KML_ECHO 1", "KML_ECHO 2",
                      "KML_WIFI_PING", "KML_TRANSFER 1048576 20", "KML_WIFI_DISCONNECTED",
                      "KML_CHECKS_DONE"]

    def profile(self, **overrides):
        data = {**self.fields, **overrides}
        self.path.write_text("".join(f"{k}={json.dumps(v)}\n" for k, v in data.items()))
        return station.profile(self.path)

    def test_private_profile(self):
        self.assertEqual(self.cfg.station.bssid, "02:00:00:00:00:a1")
        self.assertEqual(self.profile(frequency=5180).frequency, 5180)
        for bad in (dict(ssid="x\nb"), dict(ssid=""), dict(ssid="x" * 33), dict(ssid="-x"),
                    dict(bssid="00:00:00:00:00:00"), dict(bssid="ff:ff:ff:ff:ff:ff"),
                    dict(frequency=1), dict(frequency="2412"), dict(peer="127.0.0.1"),
                    dict(peer="192.168.1.255"), dict(peer="8.8.8.8"), dict(peer=7),
                    dict(security="wpa"), dict(password="private")):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                self.profile(**bad)
            self.assertNotIn("Test Network", str(caught.exception))

    def test_profile_guardrails(self):
        project.validate_device(self.cfg, self.opts)
        for opts in (usb.Options(), usb.Options(tablet=True, require_bound=True),
                     usb.Options("1234:abcd"), replace(self.opts, replug=True)):
            with self.assertRaises(ValueError):
                project.validate_device(self.cfg, opts)
        for change in (dict(interface="wlan0"), dict(min_mbps=0), dict(min_mbps=float("nan")),
                       dict(station=None), dict(throughput=False)):
            with self.assertRaises(ValueError):
                project.validate_device(replace(self.cfg, **change), self.opts)

    def test_guest_config_and_digest(self):
        station.install(self.tmp, self.cfg)
        self.assertEqual((self.tmp / "station-profile").read_text().splitlines(),
                         ["Test Network", "02:00:00:00:00:a1", "2412", "192.168.88.2"])
        self.assertFalse((self.tmp / "fixture").exists())
        self.assertEqual((self.tmp / "throughput").read_text().strip(),
                         hashlib.sha256(bytes(range(256)) * 4096).hexdigest())

    def test_ordered_evidence_and_privacy(self):
        log = "\n".join(self.lines)
        project.validate_log(log, "7", self.cfg, ["demo"])
        for idx in range(len(self.lines)):
            with self.subTest(idx=idx), self.assertRaises(RuntimeError):
                project.validate_log("\n".join(self.lines[:idx] + self.lines[idx+1:]), "7", self.cfg, ["demo"])
        record = wifi.evidence(log, physical=True, throughput=True, minimum=1)
        self.assertEqual(record["download"]["mbps"], 41.943)
        self.assertEqual(record["download"]["milliseconds"], 200)
        (self.tmp / "serial.log").write_text(log)
        diagnostics.analyze(self.tmp, dict(module="demo", action="test", stage="done",
                                           status="passed", wifi=record))
        html = (self.tmp / "report.html").read_text()
        self.assertIn("USB Wi-Fi station", html)
        self.assertNotIn("Simulated Wi-Fi", html)
        self.assertNotIn(self.cfg.station.bssid, html)
        self.assertNotIn(self.cfg.station.ssid, html)

    def test_invalid_download_and_minimum(self):
        log = "\n".join(self.lines)
        for bad in ("1048575 20", "1048576 0", "1048576 20\nKML_TRANSFER 1048576 20"):
            with self.assertRaisesRegex(RuntimeError, "measurement"):
                wifi.validate(log.replace("1048576 20", bad), "", True, True, 1)
        with self.assertRaisesRegex(RuntimeError, "below required"):
            wifi.validate(log, "", True, True, 100)
        with self.assertRaises(RuntimeError):
            wifi.validate(log, "", False, True)

    def test_comparison_only_uses_matching_backends(self):
        def row(backend, rate):
            return {"wifi": {"backend": backend, "download": {"bytes": 1048576, "mbps": rate}}}
        self.assertEqual(suite.rate_delta(row("usb", 20), row("usb", 15)), -25)
        self.assertIsNone(suite.rate_delta(row("usb", 20), row(wifi.MODULE, 10)))
        self.assertIsNone(suite.rate_delta({}, {}))

    def test_one_shot_peer(self):
        with patch.object(peer.socket, "socket") as factory:
            with self.assertRaises(ValueError):
                peer.serve("0.0.0.0")
            factory.assert_not_called()
            listener = factory.return_value.__enter__.return_value
            conn = factory.return_value
            listener.accept.return_value = conn, ("192.168.88.3", 5555)
            peer.serve("192.168.88.2")
            listener.bind.assert_called_once_with(("192.168.88.2", 39113))
            conn.sendall.assert_called_once_with(bytes(range(256)) * 4096)
