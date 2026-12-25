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

    def test_config_error_names_the_unknown_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "bad config.toml"
            config.write_text('[module]\nname = "demo"\n[test]\ntimeuot = 5\n')
            result = self.invoke("test", str(config))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown configuration keys: timeuot", result.stderr)
