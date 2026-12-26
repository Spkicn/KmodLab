# SPDX-License-Identifier: GPL-2.0-only
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from kmodlab import firmware, runner, suite, usb
from kmodlab.project import Project, config_path, parse, validate_device, validate_log


class FirmwareTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.files = self.root / "private"
        self.path = self.files / "demo/a.bin"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"demo")
        self.pin = hashlib.sha256(b"demo").hexdigest()
        self.entries = (("demo/a.bin", self.pin),)
        self.project = Project(self.root, "example", firmware=self.entries, firmware_dir=self.files)

    def test_parse_and_normalize(self):
        (self.root / "Kbuild").touch()
        path = self.root / "kmodlab.toml"
        config = ('[module]\nname="example"\n[firmware]\n"demo/a.bin"="' + self.pin.upper() +
                  '"\n[test]\nusb_ready=')
        path.write_text(config + '"/dev/example"')
        project = parse(path)
        self.assertEqual(project.firmware, self.entries)
        self.assertIsNone(project.firmware_dir)
        self.assertEqual(project.usb_ready, "/dev/example")
        for invalid in ('"/proc/one"', '"/sys/../dev/a"', '"/dev/a b"', '"/dev/"', '7'):
            path.write_text(config + invalid)
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "usb_ready"):
                parse(path)

    def test_reject_ambiguous_paths_and_invalid_pins(self):
        for name in ("", "/a", "./a", "../a", "dir//a", "a/..", "a/./b", "a/", "a b", "a\nb",
                     "a\\b", "regulatory.db", "regulatory.db.p7s", "a" * 256, "a/" * 16 + "b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                firmware.manifest({name: self.pin})
        for bad in ({}, [], {"a": 2}, {"a": "g" * 64}, {"a": "abc"}, {"a": {"bin": self.pin}},
                    {"a/b": self.pin, "a": self.pin}, {str(n): self.pin for n in range(65)}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                firmware.manifest(bad)

    def test_install_uses_exact_verified_snapshot(self):
        other = self.files / "unlisted.bin"
        other.write_bytes(b"extra")
        files = firmware.verify(self.files, self.entries)
        self.path.write_bytes(b"changed")
        guest = self.root / "guest"
        firmware.install(guest, self.entries, files)
        self.assertEqual((guest / "lib/firmware/demo/a.bin").read_bytes(), b"demo")
        self.assertFalse((guest / "lib/firmware/unlisted.bin").exists())
        self.assertEqual((guest / "firmware-checks").read_text(), f"{self.pin} demo/a.bin\n")

    def test_file_types_and_total_size(self):
        (self.files / "b").write_bytes(b"demo")
        with patch.object(firmware, "MAX_BYTES", 7), self.assertRaisesRegex(ValueError, "aggregate"):
            firmware.verify(self.files, self.entries + (("b", self.pin),))
        self.path.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Empty"):
            firmware.verify(self.files, self.entries)
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaisesRegex(ValueError, "regular file"):
            firmware.verify(self.files, self.entries)

    def test_no_symlinks_or_private_paths_in_errors(self):
        (self.root / "alias").symlink_to(self.files)
        (self.files / "folder").symlink_to(self.path.parent)
        (self.files / "link").symlink_to(self.path)
        for directory, name in ((config_path("alias", self.root, resolve=False), "demo/a.bin"),
                                (self.files, "folder/a.bin"), (self.files, "link"), (self.files, "missing")):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Cannot read") as error:
                firmware.verify(directory, ((name, self.pin),))
            self.assertNotIn(str(self.root), str(error.exception))

    def test_wrong_content_fails_before_setup_and_attachment(self):
        self.path.write_bytes(b"wrong")
        out = self.root / "out"
        project = replace(self.project, usb=usb.Options("1234:5678"))
        with patch.object(runner.sdk, "setup") as setup, patch.object(usb, "attachment") as attach, \
                redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            runner.run_one("test", project, out, None, True)
        setup.assert_not_called()
        attach.assert_not_called()
        status = json.loads((out / "status.json").read_text())
        self.assertEqual((status["stage"], status["status"]), ("firmware", "failed"))
        self.assertNotIn(str(self.files), str(status))

    def test_opt_in_and_physical_requirements(self):
        unconfigured = replace(self.project, firmware_dir=None, usb_ready="/dev/example")
        validate_device(unconfigured, usb.Options())
        with self.assertRaisesRegex(ValueError, "firmware-dir"):
            validate_device(unconfigured, usb.Options("1234:abcd", require_bound=True))
        with self.assertRaisesRegex(ValueError, "require-bound"):
            validate_device(unconfigured, usb.Options(tablet=True))
        with self.assertRaisesRegex(ValueError, "pinned"):
            validate_device(replace(self.project, firmware=()), usb.Options())

    def test_guest_checks_precede_modules(self):
        marker = "KML_FIRMWARE_OK demo/a.bin"
        base = ["KML_KERNEL 7", "KML_LOADED example", "KML_CHECKS_DONE"]
        validate_log("\n".join(base), "7", replace(self.project, firmware_dir=None), ["example"])
        for index in (0, 2, 3):
            with self.assertRaisesRegex(RuntimeError, "marker"):
                validate_log("\n".join(base[:index] + [marker] + base[index:]), "7", self.project, ["example"])
        base.insert(1, marker)
        validate_log("\n".join(base), "7", self.project, ["example"])

    def test_compare_detects_injection_and_digest_change(self):
        key = ("", "example", "test", "7")
        before = {key: {"status": "passed"}}
        after = {key: {"status": "passed", "firmware": [{"name": "a", "sha256": self.pin, "bytes": 4}]}}
        self.assertTrue(suite.differences(before, after)[0]["firmware_changed"])
        self.assertFalse(suite.differences(after, after)[0]["firmware_changed"])
        before[key]["firmware"] = [{"name": "a", "sha256": "0" * 64, "bytes": 4}]
        self.assertTrue(suite.differences(before, after)[0]["firmware_changed"])
