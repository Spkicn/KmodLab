# SPDX-License-Identifier: GPL-2.0-only
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock

from kmodlab import model, redir, report, scaffold

CONTROL = Path(__file__).resolve().parents[1] / "examples/control"
DEVICE = (CONTROL / "device.toml").read_bytes()
SPEC = model.parse(DEVICE)
STATUS = model.Setup(0xc0, 0x30)
READ = model.Setup(0xc0, 0x11, index=32)
WRITE = model.Setup(0x40, 0x10, index=32)
START = model.Setup(0x40, 0x20, value=1)
SEQUENCE = b"""
[device]
name = "EP0"
id = "f055:0006"
endpoints = []

[registers]
mode = "00 00"

[[step]]
control = { type = 0x41, request = 1, index = 2 }
register = "mode"

[[step]]
control = { type = 0xc1, request = 2, index = 2 }
register = "mode"
length = 8
"""


class SchemaTests(unittest.TestCase):
    def test_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "control-device"
            scaffold.create(folder, "control")
            for file in ("device.toml", "mismatch.toml"):
                self.assertEqual(model.load(folder / file), model.load(CONTROL / file))

    def test_control_only_interface(self):
        spec = model.parse(SEQUENCE)
        config = redir.descriptors(spec)[512]
        self.assertEqual((len(config), config[13]), (18, 0))

    def test_invalid_control_fields(self):
        for old, new in [
            (b"type = 0x41", b"type = 0x80"), (b"type = 0x41", b"type = 0x43"),
            (b"request = 1", b"request = true"), (b"request = 1", b"request = 256"),
            (b"index = 2", b"index = 65536"), (b"index = 2", b"value = -1"),
            (b"index = 2", b"offset = 2"), (b"control =", b"endpoint = 1\ncontrol ="),
            (b"length = 8", b"length = 1"), (b"length = 8", b"length = false"),
            (b"00 00", b""), (b"00 00", b"ab" * 257),
            (b'register = "mode"', b'register = "other"'),
            (b"register =", b'stall = true\nregister ='),
            (b"register =", b'data = "11"\nregister ='),
            (b"register =", b"length = 3\nregister ="),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                model.parse(SEQUENCE.replace(old, new, 1))

    def test_state_machine_validation(self):
        for raw, reason in [
            (DEVICE + b"\n[[step]]\n", "never both"),
            (DEVICE.replace(b"[machine]", b"[other]"), "Unknown"),
            (DEVICE.replace(b'final = "running"', b'final = "absent"'), "Unreachable final"),
            (DEVICE + b'\n[[rule]]\nstate="lost"\nendpoint=130\ndata=""\n', "Unreachable rule"),
            (DEVICE + b'\n[[rule]]\nstate="ready"\nendpoint=130\ndata=""\nnext="lost"\n'
                      b'[[rule]]\nstate="lost"\nendpoint=130\ndata=""\n', "no path"),
            (DEVICE + b'\n[[rule]]\nstate="streaming"\nendpoint=130\ndata=""\n', "Ambiguous"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                model.parse(raw)


class MachineTests(unittest.TestCase):
    def setUp(self):
        self.replay = model.Replay(SPEC)
        self.replay.begin()

    def ready(self):
        replay = self.replay
        self.assertTrue(replay.control(STATUS, 8, b"").stall)
        self.assertFalse(replay.halted)
        self.assertEqual(replay.control(READ, 8, b"").data, bytes(2))

    def run_cycle(self, value):
        self.ready()
        replay = self.replay
        replay.control(WRITE, 2, value)
        self.assertEqual(replay.control(READ, 8, b"").data, value)
        replay.control(START, 0, b"")
        self.assertEqual(replay.control(STATUS, 8, b"").data, b"\x00")
        self.assertEqual(replay.control(STATUS, 8, b"").data, b"\x01")
        self.assertEqual(replay.transfer(130, 8, b"").data, value)
        replay.complete()

    def test_dynamic_data_and_replug(self):
        self.run_cycle(b"\xde\xad")
        self.replay.begin()
        self.run_cycle(b"\xbe\xef")
        data = self.replay.summary()
        self.assertEqual(data["cycles"], 2)
        self.assertEqual(data["machine"]["current"], "running")
        self.assertNotIn("steps_per_cycle", data)
        self.assertNotIn("de ad", json.dumps(data))
        self.assertTrue(all("data" not in e for e in data["transfers"]))

    def test_no_partial_register_write(self):
        self.ready()
        for count, data in [(1, b"x"), (1, b"xy"), (3, b"xyz")]:
            with self.assertRaises(RuntimeError):
                self.replay.control(WRITE, count, data)
            self.assertEqual(self.replay.registers["config"], bytes(2))
            self.assertEqual(self.replay.state, "ready")
            self.assertEqual(len(self.replay.events), 2)

    def test_incomplete_session(self):
        self.ready()
        with self.assertRaisesRegex(RuntimeError, "state ready, expected running"):
            self.replay.begin()
        self.assertEqual(self.replay.cycle, 1)

    def test_order_and_request_fields(self):
        for setup in (START, READ, model.Setup(0xc0, 0x30, 1), model.Setup(0xc0, 0x30, 0, 2),
                      model.Setup(0xc1, 0x30), model.Setup(0x40, 0x30)):
            with self.assertRaisesRegex(RuntimeError, "no rule in state cold"):
                self.replay.control(setup, 8, b"")
        with self.assertRaisesRegex(RuntimeError, "expected length 8"):
            self.replay.control(STATUS, 1, b"")

    def test_loop_limit_and_empty_session(self):
        spec = model.parse(b"""[device]
name="Poll"
id="f055:0006"
endpoints=[]
[machine]
initial="idle"
final="idle"
[[rule]]
state="idle"
control={ type=0xc0, request=48 }
data="01"
""")
        replay = model.Replay(spec)
        replay.begin()
        with self.assertRaisesRegex(RuntimeError, "after activity"):
            replay.complete()
        for _ in range(256):
            replay.control(STATUS, 1, b"")
        replay.complete()
        with self.assertRaisesRegex(RuntimeError, "256 transfers"):
            replay.control(STATUS, 1, b"")

    def test_ordered_setup_mismatch(self):
        replay = model.Replay(model.load(CONTROL / "mismatch.toml"))
        replay.begin()
        replay.control(STATUS, 8, b"")
        with self.assertRaisesRegex(RuntimeError, "step 2: .*wIndex=0x0021.*wIndex=0x0020"):
            replay.control(READ, 8, b"")
        self.assertEqual(len(replay.events), 1)

    def test_html_and_escaping(self):
        self.run_cycle(b"xy")
        data = self.replay.summary()
        data["transfers"][0]["next"] = "<untrusted>"
        data["transfers"][1]["register"] = "<bad>"
        html = report.protocol(data)
        self.assertIn("index 0x0020", html)
        self.assertIn("Register &lt;bad&gt;", html)
        self.assertIn("&lt;untrusted&gt;", html)
        self.assertIn("streaming &rarr; running", html)
        self.assertNotIn("<untrusted>", html)


class ControlTransportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.backend = redir.Backend(model.parse(SEQUENCE), folder, folder)
        self.addCleanup(self.backend.close)
        self.backend.send = Mock()
        self.backend.header = redir.LONG
        self.backend.plug()

    def request(self, request, mode, length, payload=b"", value=0, index=2):
        body = redir.CTRL.pack(mode & 128, request, mode, 0, value, index, length)
        with redirect_stdout(io.StringIO()):
            self.backend.handle(redir.CONTROL, 37, body + payload)
        kind, answer, ident = self.backend.send.call_args.args
        self.assertEqual((kind, ident), (redir.CONTROL, 37))
        return redir.CTRL.unpack_from(answer), answer[redir.CTRL.size:]

    def test_descriptor_does_not_advance_scenario(self):
        head, data = self.request(6, 128, 18, value=256, index=0)
        self.assertEqual(data, self.backend.desc[256])
        self.assertEqual(self.backend.replay.index, 0)

    def test_out_count_in_short_read_and_bus_reset(self):
        head, data = self.request(1, 0x41, 2, b"ab")
        self.assertEqual(head, (0, 1, 0x41, 0, 0, 2, 2))
        self.assertEqual(data, b"")
        self.backend.handle(redir.RESET, 0, b"")
        head, data = self.request(2, 0xc1, 8)
        self.assertEqual(head, (128, 2, 0xc1, 0, 0, 2, 2))
        self.assertEqual(data, b"ab")
        self.backend.replay.complete()

    def test_reject_malformed_data_stage(self):
        with self.assertRaisesRegex(RuntimeError, "declared"):
            self.request(1, 0x41, 1, b"ab")
        self.assertEqual(self.backend.replay.registers["mode"], bytes(2))
