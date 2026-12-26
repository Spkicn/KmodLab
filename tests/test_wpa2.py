# SPDX-License-Identifier: GPL-2.0-only
import getpass
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from examples.wifi import peer
from kmodlab import project, runner, sdk, station, suite, usb, wifi


class SecureStationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = station.profile(Path(__file__).resolve().parents[1] / "examples/wifi/station.toml")
        self.cfg = project.Project(self.root, "demo", station=self.profile, wpa2=True,
                                   throughput=True, bidirectional=True,
                                   usb=usb.Options("1234:abcd", require_bound=True))
        self.log = "\n".join(["KML_KERNEL 7", "KML_LOADED demo", *self.cfg.usb.markers(),
                              "KML_WIFI_OWNED", "KML_WIFI_SCAN", "KML_WIFI_WPA2", "KML_WIFI_ASSOCIATED",
                              "KML_WIFI_DHCP", "KML_ECHO 0", "KML_ECHO 1", "KML_ECHO 2", "KML_WIFI_PING",
                              "KML_TRANSFER 1048576 20", "KML_UPLOAD 1048576 40",
                              "KML_WIFI_DISCONNECTED", "KML_CHECKS_DONE"])

    def test_no_plaintext_or_password_in_profile(self):
        with patch.object(getpass, "getpass", return_value="example only 123"):
            station.install(self.root, self.cfg)
        key = self.root / "network-key"
        self.assertRegex(key.read_text().strip(), r"^[a-f0-9]{64}$")
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("example only", (self.root / "station-profile").read_text())
        self.assertNotIn(key.read_text().strip(), repr(self.cfg))

    def test_no_echo_fallback(self):
        for failure in (EOFError(), getpass.GetPassWarning(), OSError()):
            with patch.object(getpass, "getpass", side_effect=failure), self.assertRaisesRegex(ValueError, "hidden"):
                station.network_key(self.profile)
        with patch.object(getpass, "getpass", return_value="bad\nvalue"), self.assertRaises(ValueError):
            station.network_key(self.profile)
        self.assertNotEqual(station.network_key(None), station.network_key(None))

    def test_invalid_combinations(self):
        for kwargs in (dict(wpa2=False), dict(bidirectional=False, min_upload_mbps=1),
                       dict(min_upload_mbps=float("inf")), dict(min_upload_mbps=0),
                       dict(bidirectional=False, wifi_fault="bad-upload"),
                       dict(prepare_only=True, station=None, wpa2=False)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                station.check(replace(self.cfg, **kwargs), self.cfg.usb)

    def test_require_wpa_and_upload_in_order(self):
        project.validate_log(self.log, "7", self.cfg, ["demo"])
        for log in (self.log.replace("KML_WIFI_WPA2", ""), self.log.replace("KML_UPLOAD", "UNKNOWN"),
                    self.log.replace("KML_UPLOAD 1048576", "KML_UPLOAD 1048575"),
                    self.log.replace("KML_TRANSFER", "KML_UPLOAD"), self.log + "\nKML_UPLOAD 1048576 40",
                    self.log.replace("KML_UPLOAD 1048576 40", "KML_UPLOAD 1048576 0")):
            with self.assertRaises(RuntimeError):
                project.validate_log(log, "7", self.cfg, ["demo"])
        with self.assertRaisesRegex(RuntimeError, "upload .*below"):
            project.validate_log(self.log, "7", replace(self.cfg, min_upload_mbps=30), ["demo"])

    def test_peer_checks_exact_bytes_before_receipt(self):
        for data, valid in ((bytes(range(256)) * 4096, True), (b"short", False), (bytes(1048576), False)):
            with self.subTest(valid=valid):
                conn = Mock()
                stream = io.BytesIO(data)
                conn.recv.side_effect = stream.read
                if valid:
                    peer.verify_upload(conn)
                else:
                    with self.assertRaises(ValueError):
                        peer.verify_upload(conn)
                conn.sendall.assert_called_once_with(b"KML-OK\n" if valid else b"KML-NO\n")

    def test_compare_upload_rate_only_across_same_security(self):
        old = wifi.evidence(self.log, physical=True, throughput=True, wpa=True, bidirectional=True)
        self.assertEqual(old["security"], "wpa2")
        new = dict(old, upload=dict(old["upload"], mbps=old["upload"]["mbps"] / 2))
        self.assertEqual(suite.rate_delta({"wifi": old}, {"wifi": new}, "upload"), -50)
        self.assertIsNone(suite.rate_delta({"wifi": old}, {"wifi": dict(new, security="open")}, "upload"))

    def test_prepare_never_prompts_or_attaches(self):
        def image(cfg, ko, work, *args):
            (work / "root").mkdir()
            station.install(work / "root", cfg)
            (work / "initrd").write_bytes(b"sample")
            return ["demo"]

        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(sdk, "CACHE", self.root))
        self.enterContext(patch.object(sdk, "setup", return_value="7.0.0-48-generic"))
        self.enterContext(patch.object(sdk, "target_root", return_value=self.root))
        self.enterContext(patch.object(sdk, "enable_usb"))
        self.enterContext(patch.object(wifi, "setup"))
        self.enterContext(patch.object(wifi, "check_kernel"))
        self.enterContext(patch.object(runner, "build", return_value=Path(__file__)))
        self.enterContext(patch.object(runner, "initramfs", side_effect=image))
        prompt = self.enterContext(patch.object(getpass, "getpass"))
        boot = self.enterContext(patch.object(runner, "boot"))
        attach = self.enterContext(patch.object(usb, "attachment"))
        out = self.root / "out"
        runner.run_one("test", replace(self.cfg, prepare_only=True), out, None, True)
        prompt.assert_not_called()
        boot.assert_not_called()
        attach.assert_not_called()
        status = json.loads((out / "status.json").read_text())
        self.assertEqual((status["action"], status["stage"]), ("prepare", "image-ready"))
        self.assertIn("Image preparation only", (out / "report.html").read_text())
        self.assertFalse((out / "serial.log").exists())
