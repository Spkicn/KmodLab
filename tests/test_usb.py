# SPDX-License-Identifier: GPL-2.0-only
import io
import json
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from kmodlab import guest, usb
from kmodlab.project import Project, validate_log


class SelectionTests(unittest.TestCase):
    def test_invalid_combinations(self):
        for opts in ({"identity": "12:0000"}, {"identity": "*:*"}, {"busid": "1-3"},
                     {"identity": "1234:5678", "busid": "1-3,other"},
                     {"identity": "1234:5678", "tablet": True},
                     {"replug": True}, {"require_bound": True}):
            with self.subTest(options=opts), self.assertRaises(ValueError):
                usb.Options(**opts)

    def test_inventory_and_duplicate_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for port in ("1-2", "1-3", "1-2:1.0", "1-5"):
                dev = root / port
                dev.mkdir()
                for name, value in {"bDeviceClass": "09" if port == "1-5" else "00",
                                    "idVendor": "1234", "idProduct": "abCD", "devnum": "2",
                                    "busnum": "1"}.items():
                    (dev / name).write_text(value + "\n")
            found = usb.devices(root)
        self.assertEqual([d.port for d in found], ["1-2", "1-3"])
        self.assertEqual(str(found[0].node), "/dev/bus/usb/001/002")
        self.assertIsNone(usb.select("1234:0000", found))
        with self.assertRaisesRegex(RuntimeError, "Multiple"):
            usb.select("1234:abcd", found)

    def test_windows_inventory_omits_persistent_identifiers(self):
        rows = [{"BusId": "1-4", "InstanceId": r"USB\VID_1234&PID_ABCD\private",
                 "ClientIPAddress": None, "Description": "USB demo",
                 "PersistedGuid": "private-share", "IsForced": False},
                {"BusId": None, "InstanceId": None}]
        with patch.object(subprocess, "check_output", return_value=json.dumps({"Devices": rows}).encode()):
            public = list(usb.windows_devices("usbipd"))
        self.assertEqual(public[0]["identity"], "1234:abcd")
        self.assertNotIn("private", str(public))

    def test_device_address_and_id_are_pinned(self):
        opts = usb.Options("1234:ABCD")
        device = usb.Device(opts.identity, 2, 17, "2-1", "")
        props = usb.qemu_device(opts, device)
        self.assertEqual((props["hostbus"], props["hostaddr"]), (2, 17))
        self.assertEqual((props["vendorid"], props["productid"]), (0x1234, 0xabcd))
        self.assertFalse(props["guest-reset"])
        with self.assertRaises(RuntimeError):
            usb.qemu_device(usb.Options("1234:0000"), device)

    def test_emulated_device_never_uses_usbipd(self):
        with patch.object(usb, "usbipd") as exe:
            opts = usb.Options(tablet=True)
            with usb.attachment(opts) as dev:
                self.assertEqual(usb.qemu_device(opts, dev)["driver"], "usb-tablet")
            exe.assert_not_called()


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.opts = usb.Options("1234:abcd", "1-3")
        self.row = {"busid": "1-3", "identity": "1234:abcd", "shared": True,
                    "attached": False, "share": "owned"}
        self.enterContext(patch.object(usb, "usbipd", return_value="usbipd.exe"))
        self.enterContext(patch.object(usb, "devices", return_value=[]))
        self.wait = self.enterContext(patch.object(usb, "wait_device"))
        self.states = self.enterContext(patch.object(usb, "windows_devices"))
        self.states.side_effect = [[self.row], [dict(self.row, attached=True)]]
        self.call = self.enterContext(patch.object(subprocess, "run"))

    def commands(self):
        return [c.args[0][1] for c in self.call.call_args_list]

    def test_reject_mismatch_and_existing_attachments(self):
        for values in ({"identity": "aaaa:bbbb"}, {"busid": "2-3"}, {"shared": False}, {"attached": True}):
            with self.subTest(values=values), self.assertRaises(RuntimeError):
                usb.check_windows(self.opts, [dict(self.row, **values)])
        self.call.assert_not_called()

    def test_detach_on_failure_or_interrupt(self):
        with self.assertRaises(KeyboardInterrupt), usb.physical(self.opts):
            raise KeyboardInterrupt
        self.assertEqual(self.commands(), ["attach", "detach"])

    def test_timeout_during_enumeration(self):
        self.wait.side_effect = RuntimeError("No Linux USB device")
        with self.assertRaises(RuntimeError), usb.physical(self.opts):
            self.fail("Guest started without a device")
        self.assertEqual(self.commands(), ["attach", "detach"])

    def test_attach_denied_does_not_detach_another_client(self):
        self.call.side_effect = subprocess.CalledProcessError(1, "attach")
        with self.assertRaises(subprocess.CalledProcessError), usb.physical(self.opts):
            self.fail("Attach unexpectedly succeeded")
        self.assertEqual(self.commands(), ["attach"])

    def test_do_not_detach_replacement(self):
        self.states.side_effect = [[self.row], [dict(self.row, attached=True, share="other")]]
        with usb.physical(self.opts):
            pass
        self.assertEqual(self.commands(), ["attach"])

    def test_existing_linux_device_is_left_alone(self):
        with usb.physical(usb.Options("1234:abcd")):
            pass
        self.call.assert_not_called()


class GuestTests(unittest.TestCase):
    def test_replug_requires_two_bindings_in_order(self):
        opts = usb.Options(tablet=True, require_bound=True, replug=True)
        cfg = Project(Path("."), "demo", usb=opts)
        lines = ["KML_KERNEL 7", "KML_LOADED demo", "KML_USB_READY",
                 "KML_USB_PRESENT 0627:0001", "KML_USB_BOUND", "KML_USB_REMOVE",
                 "KML_USB_ABSENT", "KML_USB_PRESENT 0627:0001", "KML_USB_BOUND", "KML_CHECKS_DONE"]
        validate_log("\n".join(lines), "7", cfg, ["demo"])
        for index in range(2, 9):
            with self.subTest(index=index), self.assertRaises(RuntimeError):
                validate_log("\n".join(lines[:index] + lines[index + 1:]), "7", cfg, ["demo"])

    def test_qmp_deletion_event_before_command_reply(self):
        left, right = socket.socketpair()
        with left, right:
            right.sendall(b'{"QMP":{}}\n{"return":{}}\n'
                          b'{"event":"DEVICE_DELETED","data":{"device":"kmlusb"}}\n{"return":{}}\n')
            left.settimeout(1)
            monitor = guest.Monitor(left)
            with monitor.stream:
                monitor.remove()
                self.assertTrue(monitor.deleted)

    def test_live_log_and_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "serial.log"
            with redirect_stdout(io.StringIO()) as console:
                guest.supervise([sys.executable, "-c", "print('guest output')"], None,
                                Path(tmp), log, 5, usb.Options(live=True), None)
            self.assertEqual(log.read_text(), "guest output\n")
            self.assertEqual(console.getvalue(), "guest output\n")

    def test_silent_guest_times_out(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(RuntimeError, "timed out"):
            guest.supervise([sys.executable, "-c", "import time; time.sleep(10)"], None,
                            Path(tmp), Path(tmp) / "log", 0.15, usb.Options(), None)
