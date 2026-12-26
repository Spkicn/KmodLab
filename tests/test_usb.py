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

    def test_linux_network_flags_follow_usb_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            net = root / "net"
            device = usb.Device("1234:abcd", 1, 2, "1-2", "")
            for port in ("1-2", "1-20"):
                interface = root / port / f"{port}:1.0"
                interface.mkdir(parents=True)
                nic = net / port
                nic.mkdir(parents=True)
                (nic / "device").symlink_to(interface)
                (nic / "flags").write_text("0x1003")
            self.assertTrue(usb.linux_network_active(device, net, root))
            (net / "1-2/flags").write_text("0x1002")
            self.assertFalse(usb.linux_network_active(device, net, root))

    def test_windows_query_fails_closed(self):
        with patch.object(subprocess, "check_output", side_effect=[b"up\r\n", b"idle\r\n", b"", OSError()]):
            self.assertTrue(usb.windows_network_active("1234:abcd"))
            self.assertFalse(usb.windows_network_active("1234:abcd"))
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    usb.windows_network_active("1234:abcd")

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
                    "attached": False, "share": "owned", "forced": False}
        self.enterContext(patch.object(usb, "usbipd", return_value="usbipd.exe"))
        self.enterContext(patch.object(usb, "devices", return_value=[]))
        self.win_active = self.enterContext(patch.object(usb, "windows_network_active", return_value=False))
        self.linux_active = self.enterContext(patch.object(usb, "linux_network_active", return_value=False))
        self.wait = self.enterContext(patch.object(usb, "wait_device"))
        self.states = self.enterContext(patch.object(usb, "windows_devices"))
        self.states.side_effect = [[self.row], [dict(self.row, attached=True)], [self.row]]
        self.call = self.enterContext(patch.object(subprocess, "run"))

    def commands(self):
        return [c.args[0][1] for c in self.call.call_args_list]

    def test_reject_mismatch_and_existing_attachments(self):
        for values in ({"identity": "aaaa:bbbb"}, {"busid": "2-3"}, {"shared": False}, {"attached": True}):
            with self.subTest(values=values), self.assertRaises(RuntimeError):
                usb.check_windows(self.opts, [dict(self.row, **values)])
        self.call.assert_not_called()

    def test_preflight_does_not_modify_ownership_or_leak_identifiers(self):
        self.call.return_value.stderr = b"USB filter 'FilterA'\nprivate device serial\nUSB filter 'FilterA'"
        self.states.side_effect = [[dict(self.row, product="private", shared=False)]]
        self.win_active.return_value = True
        with redirect_stdout(io.StringIO()) as stream:
            self.assertFalse(usb.preflight(self.opts, True))
        data = json.loads(stream.getvalue())
        self.assertEqual(self.commands(), ["list"])
        self.assertNotIn("private", stream.getvalue())
        self.assertNotIn("owned", stream.getvalue())
        self.assertEqual(len(data["issues"]), 2)
        self.assertEqual(len(data["warnings"]), 1)
        self.assertTrue(data["network_active"])
        self.assertFalse(data["ready"])

    def test_idle_preflight_does_not_attach(self):
        self.call.return_value.stderr = b""
        self.assertTrue(usb.preflight(self.opts))
        self.assertTrue(usb.preflight(usb.Options(self.opts.identity)))
        self.assertEqual(self.commands(), ["list"])
        self.linux_active.return_value = True
        self.assertFalse(usb.preflight(usb.Options(self.opts.identity)))

    def test_active_windows_adapter_blocks_attachment(self):
        self.win_active.return_value = True
        with self.assertRaisesRegex(RuntimeError, "Windows network"), usb.physical(self.opts):
            self.fail("Active device attached")
        self.call.assert_not_called()

    def test_active_linux_adapter_detaches_only_our_attachment(self):
        self.linux_active.return_value = True
        for opts in (usb.Options(self.opts.identity), self.opts):
            with self.assertRaisesRegex(RuntimeError, "Linux USB"), usb.physical(opts):
                self.fail("Active device passed through")
        self.assertEqual(self.commands(), ["attach", "detach"])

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
        with self.assertRaisesRegex(RuntimeError, "cleanup unconfirmed"), usb.physical(self.opts):
            pass
        self.assertEqual(self.commands(), ["attach"])

    def test_timeout_without_proven_ownership_never_detaches(self):
        self.call.side_effect = subprocess.TimeoutExpired("attach", 40)
        steps = []
        with self.assertRaises(subprocess.TimeoutExpired), usb.physical(self.opts, steps.append):
            self.fail("Attach unexpectedly succeeded")
        self.assertEqual(steps, ["attach-requested", "attach-unconfirmed"])
        self.assertEqual(self.commands(), ["attach"])

    def test_release_requires_confirmation_and_preserves_primary_failure(self):
        steps = []
        self.states.side_effect = [[self.row]] + [[dict(self.row, attached=True)]] * 6
        with patch.object(usb.time, "sleep"), self.assertRaisesRegex(RuntimeError, "probe error.*still attached"):
            with usb.physical(self.opts, steps.append):
                raise RuntimeError("probe error")
        self.assertEqual(steps[-1], "cleanup-unconfirmed")
        self.assertEqual(self.commands(), ["attach", "detach"])

    def test_delayed_release_only_detaches_once(self):
        self.states.side_effect = [[self.row]] + [[dict(self.row, attached=True)]] * 2 + [[self.row]]
        steps = []
        with patch.object(usb.time, "sleep"), usb.physical(self.opts, steps.append):
            pass
        self.assertEqual(steps, ["attach-requested", "attached", "linux-ready", "detach-verified"])
        self.assertEqual(self.commands(), ["attach", "detach"])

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

    def test_ready_path_required_for_each_binding(self):
        opts = usb.Options(tablet=True, require_bound=True, replug=True)
        cfg = Project(Path("."), "demo", usb=opts, usb_ready="/dev/demo")
        lines = ["KML_KERNEL 7", "KML_LOADED demo"]
        for marker in opts.markers():
            lines.append(marker)
            if marker == "KML_USB_BOUND":
                lines.append("KML_USB_READY_PATH /dev/demo")
        lines.append("KML_CHECKS_DONE")
        validate_log("\n".join(lines), "7", cfg, ["demo"])
        for index, line in enumerate(lines):
            if line.startswith("KML_USB_READY_PATH"):
                with self.assertRaisesRegex(RuntimeError, "marker"):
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
