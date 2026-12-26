# SPDX-License-Identifier: GPL-2.0-only
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from kmodlab import guest, parameters, project, suite, usb


class ParameterTests(unittest.TestCase):
    def test_override_is_sorted_and_typed(self):
        values = parameters.settings({"z": True, "a": -3, "x": False}, ["x=Y", "count=7"])
        self.assertEqual(values, (("a", "-3"), ("count", "7"), ("x", "Y"), ("z", "Y")))

    def test_bad_parameters(self):
        for table in ([], {"bad-name": 1}, {"a": 2.2}, {"a": "x\nb"}, {"a": "a b"},
                      {"a": "x=y"}, {"a": ["x"]}, {"a": "x" * 129},
                      {"p" + str(i): "x" * 128 for i in range(16)},
                      {"p" + str(i): 0 for i in range(33)}):
            with self.subTest(table=table), self.assertRaises(ValueError):
                parameters.settings(table)
        for values in (["foo"], ["foo=1", "foo=2"], ["foo="], ["=x"], ["foo=$(test)"]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                parameters.settings({}, values)

    def test_project_and_modinfo(self):
        cfg = project.parse(Path(__file__).resolve().parents[1] / "examples/usb/kmodlab.toml")
        self.assertEqual(cfg.params, (("reject_probe", "N"),))
        info = "name: labusb\nparm:  reject_probe:Reject tablet (bool)\n"
        parameters.check_names(cfg.params, info)
        with self.assertRaisesRegex(ValueError, "Unknown module parameter"):
            parameters.check_names((("reject", "Y"),), info)

    def test_readback_after_dependencies_and_before_load_marker(self):
        cfg = project.Project(Path("."), "lab", params=(("limit", "4"),))
        base = ["KML_KERNEL 7", "KML_LOADED helper", "KML_LOADED lab", "KML_CHECKS_DONE"]
        for position in (1, 2, 3):
            lines = base[:position] + ["KML_PARAM_OK limit=4"] + base[position:]
            if position == 2:
                project.validate_log("\n".join(lines), "7", cfg, ["helper", "lab"])
                lines[position] = "KML_PARAM_OK limit=3"
            with self.assertRaisesRegex(RuntimeError, "marker"):
                project.validate_log("\n".join(lines), "7", cfg, ["helper", "lab"])

    def test_compare_parameters_separate_from_status(self):
        key = ("", "lab", "test", "7")
        old = {key: {"status": "passed"}}
        new = {key: {"status": "passed", "parameters": {"debug": "1"}}}
        row = suite.differences(old, new)[0]
        self.assertTrue(row["parameters_changed"])
        self.assertEqual(row["change"], "unchanged")
        self.assertFalse(suite.differences(new, new)[0]["parameters_changed"])

    def test_failed_guest_initialization_never_takes_device(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(usb, "attachment") as attach:
            cmd = [sys.executable, "-c", "print('KML_FAIL parameter mismatch limit')"]
            with redirect_stdout(io.StringIO()):
                guest.supervise(cmd, None, Path(tmp), Path(tmp) / "log", 5, usb.Options("1234:5678"))
            attach.assert_not_called()
