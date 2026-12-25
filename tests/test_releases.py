# SPDX-License-Identifier: GPL-2.0-only
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from kmodlab import runner, sdk
from kmodlab.project import Project, parse
from kmodlab.releases import check_release, targets

FIRST = "7.0.0-9-generic"
SECOND = "7.0.0-48-generic"


class ReleaseTests(unittest.TestCase):
    def test_selection_precedence(self):
        self.assertEqual(targets(None, ()), [None])
        self.assertEqual(targets(None, (FIRST, SECOND)), [FIRST, SECOND])
        self.assertEqual(targets([SECOND, FIRST, SECOND], (FIRST,)), [SECOND, FIRST])

    def test_reject_invalid_input(self):
        for value in (None, "", 1, "../kernel", "7.0.0-48", "6.12.0-1-generic", SECOND + "/x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                check_release(value)

    def test_manifest_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "kmodlab.toml"
            (config.parent / "Kbuild").touch()
            header = '[module]\nname = "demo"\n[kernel]\nreleases = '
            config.write_text(header + f'["{FIRST}", "{SECOND}"]')
            self.assertEqual(parse(config).releases, (FIRST, SECOND))
            for invalid in ('"7.0.0-48-generic"', '[]', '[true]', '["../bad"]'):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    config.write_text(header + invalid)
                    parse(config)

    def test_only_complete_package_sets_are_listed(self):
        names = sdk.kernel_packages(FIRST) + sdk.kernel_packages(SECOND)[:-1]
        with patch.object(sdk.subprocess, "check_output", return_value="\n".join(names)):
            self.assertEqual(sdk.available(), {FIRST})


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.enterContext(patch.multiple(sdk, CACHE=root, SDK=root / "ubuntu-26.04-amd64-v1"))
        self.enterContext(patch.object(sdk, "preflight"))
        self.verify = self.enterContext(patch.object(sdk, "verify"))
        self.install = self.enterContext(patch.object(sdk, "install"))

    def add_target(self, path, release):
        path.mkdir(parents=True)
        (path / "kernel.release").write_text(release + "\n")

    def test_v01_cache_and_new_kernel_share_tools(self):
        self.add_target(sdk.SDK, FIRST)
        self.assertEqual(sdk.setup(offline=True), FIRST)
        self.verify.assert_called_with(sdk.SDK, sdk.SDK, FIRST)
        sdk.setup(SECOND)
        self.install.assert_called_once_with(SECOND, sdk.CACHE / "kernels" / SECOND, with_tools=False)
        self.assertEqual(sdk.default_release(), FIRST)

    def test_first_kernel_bootstraps_tools(self):
        sdk.setup(FIRST)
        self.install.assert_called_once_with(FIRST, sdk.SDK, with_tools=True)

    def test_offline_never_installs(self):
        for release in (None, FIRST):
            with self.subTest(release=release), self.assertRaises(RuntimeError):
                sdk.setup(release, offline=True)
        self.install.assert_not_called()

    def test_selection_persists_and_can_be_overridden(self):
        self.add_target(sdk.SDK, FIRST)
        self.add_target(sdk.target_root(SECOND), SECOND)
        self.assertEqual(sdk.cached_releases(), [SECOND, FIRST])
        sdk.use(SECOND)
        self.assertEqual(sdk.setup(offline=True), SECOND)
        self.assertEqual(sdk.setup(FIRST, offline=True), FIRST)
        self.assertEqual(sdk.default_release(), SECOND)
        self.install.assert_not_called()

    def test_failed_selection_does_not_change_default(self):
        self.add_target(sdk.SDK, FIRST)
        with self.assertRaises(RuntimeError):
            sdk.use(SECOND)
        self.add_target(sdk.target_root(SECOND), SECOND)
        self.verify.side_effect = RuntimeError("Incomplete")
        with self.assertRaises(RuntimeError):
            sdk.use(SECOND)
        self.assertEqual(sdk.default_release(), FIRST)


class MatrixTests(unittest.TestCase):
    def test_failing_target_does_not_stop_later_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = Project(base, "demo")
            self.enterContext(patch.object(sdk, "CACHE", base))
            setup = self.enterContext(patch.object(sdk, "setup",
                                                    side_effect=[RuntimeError("missing"), SECOND]))
            fake = base / "demo.ko"
            fake.write_bytes(b"fixture")
            self.enterContext(patch.object(runner, "build", return_value=fake))
            with redirect_stdout(StringIO()), self.assertRaisesRegex(RuntimeError, FIRST):
                runner.run("build", project, base / "runs", [FIRST, SECOND], offline=True)
            self.assertEqual(setup.call_count, 2)
            summary = next(base.glob("runs/*/matrix.json"))
            report = json.loads(summary.read_text())
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["results"][0]["stage"], "setup")
            self.assertEqual(report["results"][1]["status"], "passed")
            for release in (FIRST, SECOND):
                self.assertTrue((summary.parent / release / "status.json").is_file())
