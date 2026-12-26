# SPDX-License-Identifier: GPL-2.0-only
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kmodlab import custom, diagnostics, project, releases, runner, sdk, suite

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CUSTOM = "7.0.14-kml-debug"
STOCK = "7.0.0-48-generic"


class PrivateKernelTests(unittest.TestCase):
    def test_release_names(self):
        self.assertEqual(releases.targets([STOCK, CUSTOM, CUSTOM], ()), [STOCK, CUSTOM])
        for invalid in ("7.0.0-kml-", "7.0.14-kml-../other", "7.0.14-kml-Test", "7.1.0-kml-debug"):
            with self.assertRaises(ValueError):
                releases.check_release(invalid)

    def test_unknown_custom_release_never_uses_apt(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sdk, "preflight"), \
                patch.object(sdk, "install") as install:
            root = Path(tmp)
            with patch.multiple(sdk, CACHE=root, SDK=root / "tools"), self.assertRaises(RuntimeError):
                sdk.setup(CUSTOM)
            install.assert_not_called()

    def test_config_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            fragment = Path(tmp) / "extra.config"
            fragment.write_text("# local\nCONFIG_NR_CPUS=2\n# CONFIG_KASAN is not set\n")
            merged, extra = custom.config(fragment)
            self.assertEqual(extra, {"CONFIG_NR_CPUS": "2", "CONFIG_KASAN": "n"})
            self.assertEqual(merged.count("CONFIG_NR_CPUS="), 1)
            self.assertEqual(custom.features(merged), dict(kasan=False, lockdep=True, kmemleak=True))
            for bad in ("CONFIG_X=$(bad)", "X=y", "CONFIG_X=y\nCONFIG_X=n", "CONFIG_LOCALVERSION_AUTO=y"):
                fragment.write_text(bad)
                with self.assertRaises(ValueError):
                    custom.config(fragment)

    def test_build_name_and_jobs_checked_before_setup(self):
        with patch.object(sdk, "setup") as setup:
            for name, jobs in (("../debug", 1), ("a", 0), ("b", 65), ("Test", 2)):
                with self.assertRaises(ValueError):
                    custom.build(name, jobs)
            setup.assert_not_called()

    def test_guest_must_finish_requested_scan(self):
        cfg = project.Project(Path("."), "demo", kmemleak=True)
        lines = ["KML_KERNEL test", "KML_KMEMLEAK_READY", "KML_LOADED demo",
                 "KML_KMEMLEAK_CLEAN", "KML_CHECKS_DONE"]
        project.validate_log("\n".join(lines), "test", cfg, ["demo"])
        for pos in (1, 3):
            with self.assertRaises(RuntimeError):
                project.validate_log("\n".join(lines[:pos] + lines[pos + 1:]), "test", cfg, ["demo"])

    def test_reports_observed_initialization_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            status = dict(action="test", module="demo", stage="boot", status="failed",
                          kmemleak_requested=True, instrumentation={"kasan": True, "lockdep": True})
            (folder / "serial.log").write_text("KernelAddressSanitizer initialized\nKML_KMEMLEAK_READY\n"
                                               "unreferenced object\nKML_FAIL kmemleak-found\n")
            data = diagnostics.analyze(folder, status)
            self.assertEqual(data["kmemleak_scan"], "suspected leaks")
            self.assertTrue(data["initialized"]["kasan"])
            self.assertFalse(data["initialized"]["lockdep"])
            self.assertIn("unreferenced object", json.loads((folder / "incident.json").read_text())["context"])

    def test_lock_diagnostics(self):
        for message in ("possible circular locking dependency detected", "possible recursive locking detected",
                        "inconsistent lock state", "held lock freed"):
            self.assertIsNotNone(diagnostics.FAULT.search(message))
        self.assertIsNone(diagnostics.FAULT.search("Lock dependency validator: enabled"))


class SuiteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.spec = self.path / "suite.toml"
        self.case = '[[case]]\nname="nic"\nconfig="' + str(EXAMPLES / "vnet/kmodlab.toml") + '"\n'
        self.spec.write_text(self.case)
        self.enterContext(patch("builtins.print"))

    def test_bundled_cases_are_virtual(self):
        cases = suite.load(EXAMPLES / "regression.toml")
        self.assertEqual(len(cases), 5)
        self.assertTrue(all(not cfg.usb.identity or cfg.usb.virtual for cfg in cases.values()))
        self.assertEqual(cases["async-timeout"].usb.sessions, 2)

    def test_reject_invalid_suite_before_boot(self):
        for extra in (self.case, 'usb = "1234:abcd"', 'windows_bus = "1-2"', 'replug = "yes"',
                      "cycles = 2", "usb_trace = true", "unknown = false"):
            self.spec.write_text(self.case + extra)
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                suite.load(self.spec)
        for value in ("../nic", "a/b", "con", "COM1", "x" * 49):
            with self.assertRaises(ValueError):
                suite.case_id(value)

    def test_failure_continues_and_can_regenerate(self):
        def run_case(action, cfg, folder, version, offline):
            self.assertTrue(offline)
            status = "failed" if version == CUSTOM else "passed"
            runner.save_json(folder / "status.json", dict(action=action, module=cfg.name,
                             kernel=version, stage="boot", status=status))
            if status == "failed":
                raise RuntimeError("fixture")

        with patch.object(runner, "run_one", side_effect=run_case), self.assertRaisesRegex(RuntimeError, "Suite"):
            suite.execute(self.spec, self.path, [CUSTOM, STOCK], offline=True)
        folder = next(self.path.glob("suite-*"))
        data = json.loads((folder / "suite.json").read_text())
        self.assertEqual([row["status"] for row in data["results"]], ["failed", "passed"])
        diagnostics.regenerate(folder)
        self.assertTrue((folder / "nic" / STOCK / "report.html").is_file())
        self.assertIn(f"nic/{CUSTOM}/report.html", (folder / "report.html").read_text())

    def test_suite_index_distinguishes_unselected_kernels_from_failures(self):
        rows = [dict(case="link", kernel=STOCK, status="passed"),
                dict(case="retry", kernel=CUSTOM, status="failed")]
        suite.render(self.path, dict(results=rows, requested=2, status="failed"))
        html = (self.path / "report.html").read_text()
        self.assertEqual(html.count("Not targeted"), 2)
        self.assertEqual(html.count('<a href="'), 2)
        self.assertIn(f'data-kernel="{CUSTOM}"><a href="retry/{CUSTOM}/report.html"', html)
        self.assertNotIn(f'link/{CUSTOM}/report.html', html)

    def test_compare_status_and_digest(self):
        row = dict(action="test", kernel=STOCK, module="demo", status="passed", sha256="first")
        other = dict(row, sha256="next", status="failed")
        first, second = self.path / "a", self.path / "b"
        first.mkdir()
        second.mkdir()
        runner.save_json(first / "status.json", row)
        runner.save_json(second / "status.json", other)
        (second / "report.html").write_text("preserve")
        with self.assertRaises(RuntimeError):
            suite.compare(first, second)
        result = json.loads((second / "comparison.json").read_text())["results"][0]
        self.assertEqual(result["change"], "regressed")
        self.assertTrue(result["module_changed"])
        self.assertEqual((second / "report.html").read_text(), "preserve")
        suite.compare(second, first)
        self.assertIn("fixed", (first / "comparison.html").read_text())

    def test_missing_and_added_targets(self):
        left = ("demo", "mod", "test", STOCK)
        right = ("demo", "mod", "test", CUSTOM)
        row = {"status": "passed"}
        data = suite.differences({left: row}, {right: row})
        self.assertEqual({item["change"] for item in data}, {"missing", "added"})

    def test_matrix_must_account_for_requested_kernels(self):
        row = dict(module="demo", kernel=STOCK, action="test", status="passed")
        matrix = dict(status="passed", requested=[STOCK, CUSTOM], results=[row])
        summary = self.path / "matrix.json"
        runner.save_json(summary, matrix)
        with self.assertRaisesRegex(ValueError, "Incomplete matrix"):
            suite.results(self.path)
        matrix["results"].append(dict(row, kernel=CUSTOM, status="failed"))
        runner.save_json(summary, matrix)
        with self.assertRaisesRegex(ValueError, "Summary"):
            suite.results(self.path)
        matrix["status"] = "failed"
        runner.save_json(summary, matrix)
        self.assertEqual(len(suite.results(self.path)), 2)

    def test_new_targets_are_not_digest_changes(self):
        row = dict(status="passed", sha256="data", protocol={"sha256": "example"})
        new = {("demo", "mod", "test", STOCK): row}
        for left, right in (({}, new), (new, {})):
            result, = suite.differences(left, right)
            self.assertFalse(result["module_changed"])
            self.assertFalse(result["model_changed"])

    def test_comparison_rejects_incomplete_results(self):
        for body in ({"status": "running"}, {"status": "interrupted"}, {"status": "passed", "results": []}):
            runner.save_json(self.path / "suite.json", body)
            with self.assertRaises(ValueError):
                suite.results(self.path)
