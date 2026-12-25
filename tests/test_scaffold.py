# SPDX-License-Identifier: GPL-2.0-only
import tempfile
import unittest
from pathlib import Path

from kmodlab.project import parse
from kmodlab.scaffold import TEMPLATES, create


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_all_templates_create_valid_projects(self):
        for template in TEMPLATES:
            with self.subTest(template=template):
                destination = self.root / ("demo-" + template)
                project = parse(create(destination, template))
                self.assertEqual(project.name, "demo_" + template)
                self.assertTrue((destination / (project.name + ".c")).is_file())
                self.assertIn(project.name + ".o", (destination / "Kbuild").read_text())
                if template == "usb":
                    self.assertEqual(project.sysfs, ("/sys/bus/usb/drivers/demo_usb",))
                elif template == "vnet":
                    self.assertEqual(project.interface, "lab0")
                else:
                    self.assertEqual(project.sysfs, ())

    def test_custom_module_name(self):
        config = create(self.root / "a project", "usb", "sample")
        self.assertEqual(parse(config).name, "sample")

    def test_existing_files_are_preserved(self):
        existing = self.root / "Kbuild"
        existing.write_text("keep")
        with self.assertRaisesRegex(ValueError, "already exists"):
            create(self.root, "minimal", "demo")
        self.assertEqual(existing.read_text(), "keep")
        self.assertEqual(list(self.root.iterdir()), [existing])

    def test_invalid_names_create_nothing(self):
        for name in ("", "../escape", "demo.ko", "a b", "0test", "NUL", "com1", "a" * 56):
            with self.subTest(name=name), self.assertRaises(ValueError):
                create(self.root / "demo", "minimal", name)
        self.assertFalse((self.root / "demo").exists())
