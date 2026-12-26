# SPDX-License-Identifier: GPL-2.0-only
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CliTests(unittest.TestCase):
    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "kmodlab", *args],
            cwd=Path(__file__).resolve().parents[1],
            text=True, capture_output=True,
        )

    def test_help_explains_each_command(self):
        for command, phrase in [
            ("doctor", "host environment"),
            ("kernel-build", "debug kernel"),
            ("suite", "virtual scenarios"),
            ("compare", "completed runs"),
            ("analyze", "HTML report"),
            ("gdb", "--wait-gdb"),
            ("usb", "USB devices"),
            ("model", "virtual USB model"),
            ("kernels", "default selection"),
            ("use", "cached kernel"),
            ("init", "new directory"),
            ("setup", "target kernel"),
            ("build", "verify its metadata"),
            ("test", "configured checks"),
        ]:
            with self.subTest(command=command):
                result = self.invoke(command, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(phrase, " ".join(result.stdout.split()))
                if command in ("build", "test"):
                    self.assertIn("examples/vnet/kmodlab.toml", result.stdout)

    def test_validate_model_without_booting(self):
        result = self.invoke("model", "examples/protocol/device.toml")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("f055:0005", result.stdout)
        self.assertIn("2 endpoints, 4 steps", result.stdout)
        self.assertNotIn("Results:", result.stdout)

    def test_async_summary_and_cycles(self):
        path = "examples/async/timeout.toml"
        result = self.invoke("model", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4 concurrent bulk requests", result.stdout)
        for extra in (("--cycles", "0"), ("--cycles", "33"), ("--cycles", "3", "--replug"),
                      ("--cycles", "2", "--wait-gdb")):
            with self.subTest(extra=extra):
                result = self.invoke("test", "examples/async/kmodlab.toml", "--model", path, *extra)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("Results:", result.stdout)
        self.assertIn("--cycles requires", self.invoke("test", "--cycles", "2").stderr)

    def test_ethernet_summary_and_required_interface(self):
        path = "examples/usbnet/device.toml"
        result = self.invoke("model", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ethernet, 5 frames, 128 bytes, MTU 1400", result.stdout)
        result = self.invoke("test", "examples/control/kmodlab.toml", "--model", path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("test.interface", result.stderr)
        self.assertNotIn("Results:", result.stdout)

    def test_controller_summary(self):
        result = self.invoke("model", "examples/control/device.toml")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1 endpoint, 8 rules, cold -> running, 1 register", result.stdout)
        self.assertNotIn("1 registers", result.stdout)

    def test_model_conflicts_before_setup(self):
        for extra, code in [(("--usb-tablet",), 2), (("--usb", "1234:abcd"), 2),
                            (("--windows-bus", "1-2"), 1)]:
            with self.subTest(extra=extra):
                result = self.invoke("test", "--model", "examples/protocol/device.toml", *extra)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn("model", result.stderr)
                self.assertNotIn("Results:", result.stdout)

    def test_matrix_selectors_are_exclusive(self):
        result = self.invoke("test", "-k", "7.0.0-34-generic", "--all-cached")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--all-cached", result.stderr)

    def test_physical_device_cannot_run_in_a_matrix(self):
        result = self.invoke("test", "--usb", "1234:abcd", "-k", "7.0.0-34-generic",
                             "-k", "7.0.0-48-generic")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Select one kernel", result.stderr)
        self.assertNotIn("Results:", result.stdout)

    def test_replug_needs_a_target(self):
        result = self.invoke("test", "--replug")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--usb VID:PID", result.stderr)
        self.assertNotIn("Results:", result.stdout)

    def test_debug_selector_conflict(self):
        result = self.invoke("test", "--break-at", "probe", "--wait-gdb")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--wait-gdb", result.stderr)

    def test_trace_requires_usb(self):
        result = self.invoke("test", "--usb-trace")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--usb-trace requires", result.stderr)
        self.assertNotIn("Results:", result.stdout)

    def test_invalid_release_does_not_start_a_build(self):
        result = self.invoke("build", "-k", "../bad")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Expected an Ubuntu 7.0 release", result.stderr)
        self.assertNotIn("Results:", result.stdout)

    def test_config_error_names_the_unknown_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "bad config.toml"
            config.write_text('[module]\nname = "demo"\n[test]\ntimeuot = 5\n')
            result = self.invoke("test", str(config))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown configuration keys: timeuot", result.stderr)
