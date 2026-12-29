# SPDX-License-Identifier: GPL-2.0-only
import io
import json
import selectors
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from struct import pack
from unittest.mock import patch

from kmodlab import model, redir, report, scaffold, usb

SAMPLE = Path(__file__).resolve().parents[1] / "examples/protocol"
DEVICE = (SAMPLE / "device.toml").read_bytes()
SPEC = model.parse(DEVICE)
RECOVERY = model.load(SAMPLE / "recovery.toml")


class SchemaTests(unittest.TestCase):
    def test_generated_scenarios(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "demo-protocol"
            scaffold.create(folder, "protocol")
            for scenario in ("device.toml", "recovery.toml", "mismatch.toml"):
                self.assertEqual(model.load(folder / scenario), model.load(SAMPLE / scenario))

    def test_strict_schema(self):
        for old, new in [
            (b"[device]", b"skip = true\n[device]"),
            (b"name =", b"title ="), (b"KmodLab", b"<tag>"), (b"f055:0005", b"xyz"),
            (b"0x01, 0x82", b""), (b"0x01, 0x82", b"0x01, 0x01"),
            (b"0x01", b"true"), (b"0x82", b"0x80"), (b"0x01", b"16"),
            (b"0x82", b"0x90"), (b"endpoint = 0x01", b"endpoint = 3"),
            (b"label =", b"delay ="), (b"10 01", b"xyz"), (b"10 01", b"aa" * 65536),
            (b'data = "10 01"', b'stall = "true"'), (b'data = "10 01"', b"stall = true"),
            (b'endpoint = 0x82', b'endpoint = 0x82\nstall = true'),
        ]:
            with self.subTest(field=old, replacement=new[:30]), self.assertRaises(ValueError):
                model.parse(DEVICE.replace(old, new, 1))

    def test_bounds(self):
        head = DEVICE.split(b"[[step]]")[0]
        step = b'[[step]]\nendpoint = 1\ndata = ""\n'
        for count in (0, 257):
            with self.assertRaisesRegex(ValueError, "256"):
                model.parse(head + step * count)
        self.assertEqual(len(model.parse(head + step * 256).steps), 256)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large.toml"
            path.write_bytes(DEVICE + b" " * model.MAX_MODEL_BYTES)
            with self.assertRaisesRegex(ValueError, "8 MiB"):
                model.load(path)

    def test_model_never_selects_hardware(self):
        opts = usb.Options(model=SPEC, replug=True)
        self.assertTrue(opts.require_bound)
        self.assertEqual(opts.markers().count("KML_USB_BOUND"), 2)
        with patch.object(usb, "physical") as physical, patch.object(usb, "usbipd") as inventory:
            with usb.attachment(opts) as device:
                self.assertIsNone(device)
                self.assertEqual(usb.qemu_device(opts, device)["driver"], "usb-redir")
            physical.assert_not_called()
            inventory.assert_not_called()


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.replay = model.Replay(SPEC)
        self.replay.begin()

    def test_short_reads_and_second_cycle(self):
        replay = self.replay
        for cycle in (1, 2):
            if cycle > 1:
                replay.begin()
            replay.transfer(1, 5, b"HELLO")
            self.assertEqual(replay.transfer(130, 64, b"").data, b"READY")
            replay.transfer(1, 2, b"\x10\x01")
            replay.transfer(130, 64, b"")
            replay.complete()
        summary = replay.summary()
        self.assertEqual(len(summary["transfers"]), 8)
        self.assertEqual(summary["cycles"], 2)
        self.assertNotIn("READY", json.dumps(summary))
        self.assertNotIn("52 45 41", json.dumps(summary))
        with self.assertRaisesRegex(RuntimeError, "unexpected transfer"):
            replay.transfer(130, 64, b"")

    def test_wrong_direction(self):
        with self.assertRaisesRegex(RuntimeError, "expected endpoint 0x01, got 0x82"):
            self.replay.transfer(130, 64, b"")

    def test_out_first_difference(self):
        for data, offset in [(b"HE", 2), (b"HELLO!", 5), (b"HELOO", 3)]:
            with self.assertRaisesRegex(RuntimeError, f"OUT mismatch at byte {offset}"):
                self.replay.transfer(1, len(data), data)
            self.assertNotIn(data.decode(), self.replay.error)

    def test_too_small_read(self):
        self.replay.transfer(1, 5, b"HELLO")
        with self.assertRaisesRegex(RuntimeError, "IN needs 5"):
            self.replay.transfer(130, 4, b"")

    def test_incomplete_cycle_cannot_be_skipped(self):
        with self.assertRaisesRegex(RuntimeError, "Cycle 1, step 1: missing transfer for Hello"):
            self.replay.begin()

    def test_stalled_endpoint_requires_clear(self):
        replay = model.Replay(RECOVERY)
        replay.begin()
        replay.transfer(1, 5, b"HELLO")
        self.assertTrue(replay.transfer(130, 64, b"").stall)
        replay.clear_halt(1)
        with self.assertRaisesRegex(RuntimeError, "CLEAR_FEATURE"):
            replay.transfer(130, 64, b"")

    def test_late_clear_marks_the_correct_step(self):
        replay = model.Replay(model.parse(DEVICE.replace(b'label = "Hello"', b'stall = true')))
        replay.begin()
        replay.transfer(1, 5, b"HELLO")
        replay.transfer(130, 64, b"")
        replay.clear_halt(1)
        self.assertEqual(replay.events[0]["bytes"], 0)
        self.assertEqual(replay.recoveries[0]["after_step"], 2)
        data = replay.summary()
        data["transfers"][0]["label"] = "<script>"
        html = report.protocol(data)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("STALL / CLEARED", html)
        self.assertNotIn("OK / CLEARED", html)


class TransportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.backend = redir.Backend(RECOVERY, self.folder, self.folder)
        self.addCleanup(self.backend.close)
        self.selector = selectors.DefaultSelector()
        self.addCleanup(self.selector.close)
        self.peer = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.peer.close)
        self.peer.settimeout(1)
        self.peer.connect(str(self.backend.path))
        self.backend.connect(self.selector)
        self.assertEqual(self.receive(redir.SHORT)[0], redir.HELLO)

    def receive(self, header=redir.LONG):
        kind, length, ident = header.unpack(self.peer.recv(header.size, socket.MSG_WAITALL))
        body = self.peer.recv(length, socket.MSG_WAITALL) if length else b""
        return kind, ident, body

    def feed(self, data):
        self.peer.sendall(data)
        with redirect_stdout(io.StringIO()):
            self.backend.read(self.selector)

    def handshake(self):
        hello = redir.SHORT.pack(redir.HELLO, 68, 0) + pack("<64sI", b"guest", redir.CAPS)
        self.feed(hello[:8])
        self.feed(hello[8:25])
        self.assertEqual(self.backend.replay.cycle, 0)
        self.feed(hello[25:])
        self.assertEqual([self.receive()[0] for _ in range(3)],
                         [redir.INTERFACES, redir.ENDPOINTS, redir.CONNECT])

    def request(self, kind, body):
        ident = 2**45 + 1
        self.feed(redir.LONG.pack(kind, len(body), ident) + body)
        response, echoed, result = self.receive()
        self.assertEqual((response, echoed), (kind, ident))
        return result

    def test_descriptors_and_unsupported_control(self):
        self.handshake()
        device = self.request(redir.CONTROL, redir.CTRL.pack(128, 6, 128, 0, 256, 0, 18))
        self.assertEqual(device[redir.CTRL.size + 8:][:4], b"\x55\xf0\x05\x00")
        config = self.backend.desc[512]
        self.assertEqual(len(config), 32)
        self.assertEqual((config[20], config[27]), (1, 130))
        reply = self.request(redir.CONTROL, redir.CTRL.pack(128, 6, 128, 0, 512, 0, 9))
        self.assertEqual(reply[redir.CTRL.size:], config[:9])
        reply = self.request(redir.CONTROL, redir.CTRL.pack(128, 1, 192, 0, 0, 0, 4))
        self.assertEqual(reply[3], redir.STALL)

    def test_stall_clear_retry_and_reset(self):
        self.handshake()
        self.request(redir.BULK, redir.DATA.pack(1, 0, 5, 0, 0) + b"HELLO")
        read = redir.DATA.pack(130, 0, 64, 0, 0)
        self.assertEqual(self.request(redir.BULK, read)[1], redir.STALL)
        self.request(redir.CONTROL, redir.CTRL.pack(0, 1, 2, 0, 0, 130, 0))
        self.assertEqual(self.request(redir.BULK, read)[redir.DATA.size:], b"READY")
        self.assertEqual(self.backend.replay.recoveries[0]["stall_step"], 2)
        self.feed(redir.LONG.pack(redir.SET_CONFIG, 1, 1) + b"\x01" +
                  redir.LONG.pack(redir.RESET, 0, 2))
        self.assertEqual(self.receive(), (redir.CONFIG, 1, b"\x00\x01"))
        self.assertEqual(self.backend.configuration, 0)
        self.assertEqual(self.backend.replay.index, 3)

    def test_invalid_handshake(self):
        with self.assertRaisesRegex(RuntimeError, "greeting first"):
            self.backend.handle(redir.RESET, 0, b"")
        with self.assertRaisesRegex(RuntimeError, "capabilities"):
            self.backend.handle(redir.HELLO, 0, bytes(68))
        self.handshake()
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            self.backend.handle(redir.HELLO, 0, bytes(68))

    def test_frame_limit(self):
        with self.assertRaisesRegex(RuntimeError, "1 MiB"):
            self.feed(redir.SHORT.pack(redir.HELLO, 1048577, 0))

    def test_truncated_bulk_header(self):
        self.handshake()
        with self.assertRaisesRegex(RuntimeError, "Malformed usbredir"):
            self.feed(redir.LONG.pack(redir.BULK, 1, 2) + b"x")
