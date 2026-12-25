# SPDX-License-Identifier: GPL-2.0-only
import tempfile
import unittest
from pathlib import Path

from kmodlab.project import Project, config_path, load_order, parse, validate_log


class ManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Kbuild").touch()
        self.config = self.root / "kmodlab.toml"

    def test_default(self):
        self.config.write_text('[module]\nname = "a-b"\n')
        cfg = parse(self.config)
        self.assertEqual(cfg.source, self.root.resolve())
        self.assertEqual(cfg.module, "a_b")
        self.assertEqual(cfg.timeout, 90)

    def test_relative_paths(self):
        self.assertEqual(config_path(r".\driver\lab.toml", self.root),
                         (self.root / "driver/lab.toml").resolve())

    def test_unknown_key(self):
        self.config.write_text('[module]\nname="demo"\n[test]\nsysf=[]')
        with self.assertRaises(ValueError):
            parse(self.config)

    def test_invalid_values(self):
        for value in ['timeout = true', 'timeout = 0', 'sysfs = ["/etc"]',
                      'sysfs = ["/sys/../proc"]', 'interface = "bad name"']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.config.write_text('[module]\nname="demo"\n[test]\n' + value)
                parse(self.config)

    def test_name_traversal(self):
        self.config.write_text('[module]\nname = "../bad"')
        with self.assertRaises(ValueError):
            parse(self.config)


class DependencyTests(unittest.TestCase):
    def test_shared_dependency_loaded_once(self):
        deps = {"a": ["b", "c"], "b": ["d-e"], "c": ["d_e"], "d_e": []}
        self.assertEqual(load_order("a", deps.__getitem__), ["d_e", "b", "c", "a"])

    def test_cycle(self):
        with self.assertRaises(ValueError):
            load_order("demo", lambda name: [name])


class SerialTests(unittest.TestCase):
    project = Project(Path("."), "lab", ("/sys/demo",), "lab0")
    log = ("KML_KERNEL 7.0\nKML_LOADED core\nKML_LOADED lab\n"
           "KML_EXISTS /sys/demo\nKML_LINK_CYCLE lab0\nKML_CHECKS_DONE\n")

    def verify(self, text):
        validate_log(text, "7.0", self.project, ["core", "lab"])

    def test_complete(self):
        self.verify(self.log.replace("\n", "\r\n"))

    def test_panic_after_checks(self):
        for err in ["Kernel panic", "Oops:", "KML_FAIL link-up", "BUG:", "WARNING: CPU:"]:
            with self.subTest(err=err), self.assertRaises(RuntimeError):
                self.verify(self.log + err)

    def test_missing_markers(self):
        for line in self.log.splitlines():
            with self.subTest(line=line), self.assertRaises(RuntimeError):
                self.verify(self.log.replace(line, ""))

    def test_order(self):
        with self.assertRaises(RuntimeError):
            self.verify(self.log.replace("LOADED core", "LOADED lab").replace(
                "LOADED lab\nKML_EXISTS", "LOADED core\nKML_EXISTS"))

    def test_wrong_kernel(self):
        with self.assertRaises(RuntimeError):
            self.verify(self.log.replace("7.0", "7.0.1"))
