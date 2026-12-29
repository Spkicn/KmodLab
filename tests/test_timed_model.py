# SPDX-License-Identifier: GPL-2.0-only
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock

from kmodlab import model, redir, report

HEAD = b'''[device]
name = "Timed sample"
id = "f055:0009"
endpoints = [0x01, 0x82, 0x83]
'''

TIMED = HEAD + b'''
[[step]]
label = "Write"
endpoint = 0x01
data = "01 02"

[[step]]
label = "Delayed read"
endpoint = 0x82
data = "aa bb cc"
delay_ms = 25

[[step]]
label = "Withheld read"
endpoint = 0x82
data = "11 22"
timeout = true

[[step]]
label = "Retry read"
endpoint = 0x82
data = "11 22"
'''

IDLE = HEAD + b'''
max_transfers = 8
[idle_in]
endpoint = 0x82
length = 8
max_pending = 2

[[step]]
label = "Write"
endpoint = 0x01
data = "01 02"

[[step]]
label = "Ready"
endpoint = 0x82
data = "4f 4b"
'''


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, milliseconds):
        self.now += milliseconds / 1000.0


class SchemaTests(unittest.TestCase):
    def test_transfer_limit_defaults_and_bounds(self):
        raw = b'''[device]
name = "Limits"
id = "f055:0009"
endpoints = [0x01]
max_transfers = %s
[[step]]
endpoint = 0x01
data = "01"
'''
        for value in (1, 256, 2048):
            spec = model.parse(raw % str(value).encode())
            self.assertEqual(spec.max_transfers, value)
            self.assertEqual(spec.steps[0].delay_ms, None)
            self.assertFalse(spec.steps[0].timeout)
        for value in (b"0", b"2049", b"true", b"'256'", b"-1", b"256.0"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "max_transfers"):
                model.parse(raw.replace(b"%s", value))
        legacy = b'''[device]
name = "Legacy"
id = "f055:0009"
endpoints = [0x01]
[[step]]
endpoint = 0x01
data = "01"
'''
        self.assertEqual(model.parse(legacy).max_transfers, 256)
        with self.assertRaisesRegex(ValueError, "256|1"):
            model.parse(raw % b"1" + b'[[step]]\nendpoint = 0x01\ndata = "02"\n')

    def test_max_transfers_with_other_modes_rejected(self):
        machine = b'''[device]
name = "Machine"
id = "f055:0009"
endpoints = [0x82]
max_transfers = 300
[machine]
initial = "a"
final = "a"
[[rule]]
state = "a"
endpoint = 0x82
data = ""
'''
        ethernet = b'''[device]
name = "Net"
id = "f055:0009"
endpoints = [0x01, 0x82]
max_transfers = 300
[ethernet]
mac = "02:00:00:00:00:01"
'''
        async_model = b'''[device]
name = "Async"
id = "f055:0009"
endpoints = [0x01, 0x82]
max_transfers = 300
[async]
disconnect_endpoint = 0x82
[[step]]
endpoint = 0x01
data = "01"
[[step]]
endpoint = 0x82
data = "02"
'''
        for raw in (machine, ethernet, async_model):
            with self.subTest(raw=raw[:40]), self.assertRaisesRegex(ValueError, "linear"):
                model.parse(raw)

    def test_delay_and_timeout_validation(self):
        base = b'''[device]
name = "Timing"
id = "f055:0009"
endpoints = [0x01, 0x82, 0x83]
[[step]]
endpoint = 0x82
data = "01"
%s
'''
        for line in (b'delay_ms = 1', b'delay_ms = 30000', b'timeout = true', b'timeout = false'):
            with self.subTest(line=line):
                spec = model.parse(base % line)
                self.assertTrue(spec.timed == (line != b'timeout = false'))
        for line in (b'delay_ms = 0', b'delay_ms = -1', b'delay_ms = 30001', b'delay_ms = true',
                     b'delay_ms = 1.0', b'delay_ms = "5"', b'timeout = 1', b'timeout = "true"',
                     b'delay_ms = 5\ntimeout = true', b'delay_ms = 5\nstall = true',
                     b'timeout = true\nstall = true'):
            with self.subTest(line=line), self.assertRaises(ValueError):
                model.parse(base % line)
        for endpoint in (b'0x01',):
            raw = base.replace(b'endpoint = 0x82', b'endpoint = ' + endpoint) % b'delay_ms = 5'
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, "bulk IN"):
                model.parse(raw)
        control = b'''[device]
name = "Timing"
id = "f055:0009"
endpoints = []
[[step]]
control = { type = 0xc0, request = 1 }
data = "01"
delay_ms = 5
'''
        with self.assertRaisesRegex(ValueError, "bulk IN"):
            model.parse(control)
        for raw in (
            base.replace(b'[[step]]', b'[machine]\ninitial="a"\nfinal="a"\n[[rule]]\nstate="a"') % b'delay_ms = 5',
            b'''[device]
name = "Async"
id = "f055:0009"
endpoints = [0x01, 0x82]
[async]
disconnect_endpoint = 0x82
[[step]]
endpoint = 0x01
data = "01"
[[step]]
endpoint = 0x82
data = "02"
delay_ms = 5
''',
        ):
            with self.subTest(raw=raw[:60]), self.assertRaises(ValueError):
                model.parse(raw)

    def test_idle_in_validation(self):
        base = HEAD.replace(b'endpoints = [0x01, 0x82, 0x83]', b'endpoints = [0x01, 0x82]')
        good = base + b'''[idle_in]
endpoint = 0x82
length = 64
max_pending = 2
[[step]]
endpoint = 0x01
data = "01"
'''
        spec = model.parse(good)
        self.assertEqual(spec.idle, model.IdleIn(0x82, 64, 2))
        default = b'''[device]
name = "Defaults"
id = "f055:0009"
endpoints = [0x84]
[idle_in]
endpoint = 0x84
[[step]]
endpoint = 0x84
data = "01"
'''
        self.assertEqual(model.parse(default).idle, model.IdleIn(0x84, 2048, 32))
        missing = default.replace(b"endpoint = 0x84\n[[step]]", b"[[step]]")
        with self.assertRaisesRegex(ValueError, "endpoint is required"):
            model.parse(missing)
        for old, new in [
            (b'[idle_in]', b'[idle_in]\nwait = 1'),
            (b'endpoint = 0x82', b'endpoint = 0x01'),
            (b'endpoint = 0x82', b'endpoint = 0x85'),
            (b'length = 64', b'length = 0'),
            (b'length = 64', b'length = 65536'),
            (b'length = 64', b'length = true'),
            (b'max_pending = 2', b'max_pending = 0'),
            (b'max_pending = 2', b'max_pending = 2049'),
            (b'max_pending = 2', b'max_pending = true'),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                model.parse(good.replace(old, new, 1))
        too_many = b'''[device]
name = "No room"
id = "f055:0009"
endpoints = [0x01, 0x82]
max_transfers = 1
[idle_in]
endpoint = 0x82
[[step]]
endpoint = 0x01
data = "01"
'''
        with self.assertRaisesRegex(ValueError, "exceed"):
            model.parse(too_many)
        budget = b'''[device]
name = "Budget"
id = "f055:0009"
endpoints = [0x01, 0x82]
max_transfers = %d
[idle_in]
endpoint = 0x82
length = 4
[[step]]
endpoint = 0x01
data = "01"
[[step]]
endpoint = 0x82
data = "02"
'''
        with self.assertRaisesRegex(ValueError, "exceed"):
            model.parse(budget % 2)
        self.assertEqual(model.parse(budget % 3).max_transfers, 3)
        for raw in (
            good.replace(b'[idle_in]', b'[machine]\ninitial="a"\nfinal="a"\n[idle_in]'),
            good.replace(b'[idle_in]', b'[async]\ndisconnect_endpoint = 0x82\n[idle_in]'),
        ):
            with self.assertRaisesRegex(ValueError, "idle_in|linear|Async"):
                model.parse(raw)

    def test_large_model_and_hard_cap(self):
        step = b'''[[step]]
label = "Large"
endpoint = 0x01
data = "''' + b"00" * 5000 + b'''"
'''
        raw = HEAD.replace(b'endpoints = [0x01, 0x82, 0x83]',
                           b'endpoints = [0x01]\nmax_transfers = 500') + step * 450
        self.assertGreater(len(raw), 4 * 1024 * 1024)
        self.assertLess(len(raw), model.MAX_MODEL_BYTES)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large.toml"
            path.write_bytes(raw)
            spec = model.load(path)
        self.assertEqual(len(spec.steps), 450)
        self.assertEqual(spec.max_transfers, 500)
        self.assertEqual(len(spec.steps[0].data), 5000)
        tiny = b'''[[step]]\nendpoint = 0x01\ndata = ""\n'''
        accepted = HEAD.replace(b'endpoints = [0x01, 0x82, 0x83]',
                                b'endpoints = [0x01]\nmax_transfers = 2048') + tiny * 2048
        self.assertEqual(len(model.parse(accepted).steps), 2048)
        with self.assertRaisesRegex(ValueError, "2048"):
            model.parse(accepted + tiny)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "oversize.toml"
            path.write_bytes(b" " * (model.MAX_MODEL_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "8 MiB"):
                model.load(path)
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            model.parse(b" " * (model.MAX_MODEL_BYTES + 1))


class ReplayTests(unittest.TestCase):
    def replay(self, raw=TIMED):
        clock = Clock()
        replay = model.Replay(model.parse(raw), clock=clock)
        replay.begin()
        return replay, clock

    def test_delayed_completion_uses_deadline_and_reports_elapsed(self):
        replay, clock = self.replay()
        replay.transfer(1, 2, b"\x01\x02")
        step = replay.transfer(0x82, 3, b"", ident=10)
        event = replay.events[-1]
        self.assertEqual(event["result"], "pending")
        self.assertEqual((event["bytes"], event["delay_ms"], event["request_id"]), (0, 25, 10))
        self.assertEqual(replay.pending[10].deadline, clock.now + 0.025)
        self.assertEqual(replay.service(clock.now + 0.024), [])
        with self.assertRaisesRegex(RuntimeError, "missing transfer for Withheld read"):
            replay.complete()
        clock.advance(25)
        replies = replay.service()
        self.assertEqual([key for key, _, _ in replies], [10])
        self.assertEqual(event["result"], "ok")
        self.assertEqual(event["bytes"], 3)
        self.assertEqual(event["elapsed_ms"], 25)
        self.assertEqual(replies[0][1].data, b"\xaa\xbb\xcc")
        self.assertEqual(replay.service(), [])
        self.assertNotIn("aa bb", json.dumps(replay.summary()))

    def test_parallel_delays_release_in_deadline_order(self):
        raw = HEAD + b'''
max_transfers = 4
[[step]]
label = "Slow"
endpoint = 0x82
data = "aa"
delay_ms = 50
[[step]]
label = "Fast"
endpoint = 0x82
data = "bb"
delay_ms = 10
'''
        replay, clock = self.replay(raw)
        replay.transfer(0x82, 1, b"", ident=1)
        replay.transfer(0x82, 1, b"", ident=2)
        self.assertEqual(replay.pending[1].deadline, clock.now + 0.050)
        self.assertEqual(replay.pending[2].deadline, clock.now + 0.010)
        clock.advance(10)
        self.assertEqual([key for key, _, _ in replay.service()], [2])
        self.assertEqual(replay.events[1]["result"], "ok")
        self.assertEqual(replay.events[0]["result"], "pending")
        with self.assertRaisesRegex(RuntimeError, "delayed completion"):
            replay.complete()
        clock.advance(40)
        self.assertEqual([key for key, _, _ in replay.service()], [1])
        self.assertEqual([e["result"] for e in replay.events], ["ok", "ok"])
        replay.complete()

    def test_timeout_needs_exact_cancel_and_explicit_retry(self):
        replay, _ = self.replay()
        replay.transfer(1, 2, b"\x01\x02")
        replay.transfer(0x82, 3, b"", ident=10)
        replay.pending.pop(10)
        replay.events[1].update(result="ok")
        replay.transfer(0x82, 2, b"", ident=11)
        event = replay.events[-1]
        self.assertEqual((event["result"], event["timeout"], event["bytes"]), ("pending", True, 0))
        self.assertIsNone(replay.next_deadline())
        self.assertEqual(replay.service(Clock().now + 100), [])
        with self.assertRaisesRegex(RuntimeError, "out-of-order"):
            replay.transfer(0x82, 2, b"", ident=15)
        with self.assertRaisesRegex(RuntimeError, "cancellation"):
            replay.cancel(12)
        self.assertEqual(event["result"], "pending")
        kind, _, _ = replay.cancel(11)
        self.assertEqual(kind, "timeout")
        self.assertEqual(event["result"], "timeout_cancelled")
        self.assertEqual(event["bytes"], 0)
        with self.assertRaisesRegex(RuntimeError, "cancellation"):
            replay.cancel(11)
        with self.assertRaisesRegex(RuntimeError, "expected endpoint"):
            replay.transfer(0x83, 2, b"", ident=11)
        # A completed or cancelled usbredir ID may be reused by the explicit retry.
        replay.transfer(0x82, 2, b"", ident=11)
        self.assertEqual(replay.events[-1]["result"], "ok")
        replay.complete()

    def test_last_timeout_cannot_finish_without_cancellation(self):
        raw = HEAD + b'''
[[step]]
endpoint = 0x82
data = "11 22"
timeout = true
'''
        replay, _ = self.replay(raw)
        replay.transfer(0x82, 2, b"", ident=77)
        with self.assertRaisesRegex(RuntimeError, "cancellation not observed"):
            replay.complete()
        self.assertEqual(replay.events[0]["result"], "pending")
        replay.cancel(77)
        self.assertEqual(replay.events[0]["result"], "timeout_cancelled")
        replay.complete()
        summary = replay.summary()
        self.assertEqual(summary["scheduling"]["timeouts"], {"confirmed": 1, "pending": 0})
        self.assertEqual(summary["transfers"][0]["result"], "timeout_cancelled")
        self.assertNotIn("11 22", json.dumps(summary))

    def test_cancelled_delay_never_succeeds(self):
        raw = HEAD + b'''
[[step]]
endpoint = 0x82
data = "11 22"
delay_ms = 30
'''
        replay, clock = self.replay(raw)
        replay.transfer(0x82, 2, b"", ident=5)
        with self.assertRaisesRegex(RuntimeError, "delayed completion not observed"):
            replay.complete()
        replay.cancel(5)
        self.assertEqual(replay.events[0]["result"], "cancelled")
        clock.advance(31)
        self.assertEqual(replay.service(), [])
        with self.assertRaisesRegex(RuntimeError, "cancelled early"):
            replay.complete()

    def test_idle_waits_for_timeout_resolution(self):
        raw = HEAD + b'''
[idle_in]
endpoint = 0x82
length = 8
[[step]]
label = "Withheld"
endpoint = 0x82
data = "11"
timeout = true
'''
        replay, _ = self.replay(raw)
        replay.transfer(0x82, 8, b"", ident=81)
        with self.assertRaisesRegex(RuntimeError, "before required timed steps"):
            replay.transfer(0x82, 8, b"", ident=82)
        self.assertEqual(list(replay.pending), [81])
        replay.cancel(81)
        replay.transfer(0x82, 8, b"", ident=83)
        self.assertEqual(replay.events[-1]["result"], "pending")
        replay.complete()

    def test_idle_in_requires_steps_then_matching_request(self):
        replay, _ = self.replay(IDLE)
        with self.assertRaisesRegex(RuntimeError, "expected endpoint 0x01"):
            replay.transfer(0x82, 8, b"", ident=20)
        replay.transfer(1, 2, b"\x01\x02")
        replay.transfer(0x82, 64, b"")
        with self.assertRaisesRegex(RuntimeError, "missing idle IN"):
            replay.complete()
        with self.assertRaisesRegex(RuntimeError, "expected length 8"):
            replay.transfer(0x82, 7, b"", ident=21)
        with self.assertRaisesRegex(RuntimeError, "Idle IN: expected length 8"):
            replay.transfer(0x82, 7, b"", ident=21)
        with self.assertRaisesRegex(RuntimeError, "unexpected payload"):
            replay.transfer(0x82, 8, b"x", ident=21)
        with self.assertRaisesRegex(RuntimeError, "unexpected transfer"):
            replay.transfer(1, 0, b"", ident=21)
        replay.transfer(0x82, 8, b"", ident=22)
        event = replay.events[-1]
        self.assertEqual((event["result"], event["bytes"], event["idle_in"]), ("pending", 0, True))
        self.assertEqual(event["step"], 3)
        self.assertEqual(replay.index, 2)
        replay.complete()
        replay.transfer(0x82, 8, b"", ident=23)
        with self.assertRaisesRegex(RuntimeError, "max_pending 2"):
            replay.transfer(0x82, 8, b"", ident=24)
        summary = replay.summary()
        self.assertEqual(summary["steps_per_cycle"], 2)
        idle = summary["scheduling"]["idle_in"]
        self.assertEqual((idle["observed"], idle["completed"], idle["pending"], idle["peak_pending"]),
                         (2, 0, 2, 2))
        self.assertEqual(summary["steps_per_cycle"], 2)

    def test_idle_cancel_and_cycle_cleanup(self):
        replay, _ = self.replay(IDLE)
        replay.transfer(1, 2, b"\x01\x02")
        replay.transfer(0x82, 64, b"")
        replay.transfer(0x82, 8, b"", ident=30)
        replay.transfer(0x82, 8, b"", ident=31)
        kind, _, _ = replay.cancel(30)
        self.assertEqual(kind, "idle")
        self.assertEqual(replay.events[2]["result"], "idle_cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancellation"):
            replay.cancel(30)
        replay.complete()
        summary = replay.summary()
        self.assertEqual(summary["scheduling"]["idle_in"]["cancelled"], 1)
        self.assertEqual(summary["scheduling"]["idle_in"]["pending"], 1)
        replay.begin()
        self.assertEqual(replay.events[3]["result"], "idle_disconnected")
        self.assertFalse(replay.pending)
        self.assertEqual(replay.cycle, 2)
        replay.transfer(1, 2, b"\x01\x02")
        replay.transfer(0x82, 64, b"")
        with self.assertRaisesRegex(RuntimeError, "missing idle IN"):
            replay.complete()
        replay.transfer(0x82, 8, b"", ident=32)
        replay.complete()
        summary = replay.summary()["scheduling"]["idle_in"]
        self.assertEqual(summary["observed"], 3)
        self.assertEqual(summary["peak_pending"], 2)

    def test_pending_request_ids_are_unique_but_completed_ids_reuse(self):
        raw = HEAD + b'''
[[step]]
label = "Delayed"
endpoint = 0x82
data = "aa"
delay_ms = 10
[[step]]
label = "Later"
endpoint = 0x82
data = "bb"
'''
        replay, clock = self.replay(raw)
        replay.transfer(0x82, 1, b"", ident=7)
        with self.assertRaisesRegex(RuntimeError, "duplicate pending"):
            replay.transfer(0x82, 1, b"", ident=7)
        clock.advance(10)
        self.assertEqual([key for key, _, _ in replay.service()], [7])
        replay.transfer(0x82, 1, b"", ident=7)
        self.assertEqual(replay.events[-1]["result"], "ok")
        replay.complete()

        idle_replay, _ = self.replay(IDLE)
        idle_replay.transfer(1, 2, b"\x01\x02")
        idle_replay.transfer(0x82, 64, b"")
        idle_replay.transfer(0x82, 8, b"", ident=7)
        with self.assertRaisesRegex(RuntimeError, "duplicate pending"):
            idle_replay.transfer(0x82, 8, b"", ident=7)
        kind, _, _ = idle_replay.cancel(7)
        self.assertEqual(kind, "idle")
        idle_replay.transfer(0x82, 8, b"", ident=7)
        self.assertEqual(idle_replay.events[-1]["result"], "pending")
        idle_replay.complete()

    def test_idle_counts_against_max_transfers(self):
        raw = b'''[device]
name = "Bounded"
id = "f055:0009"
endpoints = [0x01, 0x82]
max_transfers = 3
[idle_in]
endpoint = 0x82
length = 4
max_pending = 4
[[step]]
endpoint = 0x01
data = "01"
[[step]]
endpoint = 0x82
data = "02"
'''
        replay, _ = self.replay(raw)
        replay.transfer(1, 1, b"\x01")
        replay.transfer(0x82, 4, b"")
        replay.transfer(0x82, 4, b"", ident=40)
        with self.assertRaisesRegex(RuntimeError, "3 transfers per session limit"):
            replay.transfer(0x82, 4, b"", ident=41)
        replay.complete()

    def test_hanging_idle_is_allowed_at_normal_end(self):
        replay, _ = self.replay(IDLE)
        replay.transfer(1, 2, b"\x01\x02")
        replay.transfer(0x82, 64, b"")
        replay.transfer(0x82, 8, b"", ident=50)
        replay.complete()
        summary = replay.summary()
        self.assertEqual(summary["error"], "")
        self.assertEqual(summary["scheduling"]["pending"], 1)
        self.assertEqual(summary["transfers"][-1]["result"], "pending")

    def test_report_renders_new_results(self):
        replay, clock = self.replay()
        replay.transfer(1, 2, b"\x01\x02")
        replay.transfer(0x82, 3, b"", ident=10)
        clock.advance(25)
        replay.service()
        replay.transfer(0x82, 2, b"", ident=11)
        replay.cancel(11)
        replay.transfer(0x82, 2, b"", ident=12)
        replay.complete()
        summary = replay.summary()
        html = report.protocol(summary)
        self.assertIn("OK", html)
        self.assertIn("TIMEOUT_CANCELLED", html)


class TransportTests(unittest.TestCase):
    def start(self, raw=TIMED):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.clock = Clock()
        backend = redir.Backend(model.parse(raw), folder, folder, clock=self.clock)
        self.addCleanup(backend.close)
        backend.header = redir.LONG
        backend.send = Mock()
        with redirect_stdout(io.StringIO()):
            backend.plug()
        backend.send.reset_mock()
        self.backend = backend
        return backend

    def bulk(self, ep, length, ident, payload=b"", stream=0):
        body = redir.DATA.pack(ep, 0, length, stream, 0) + payload
        with redirect_stdout(io.StringIO()):
            self.backend.handle(redir.BULK, ident, body)

    def reply(self, call):
        kind, body, ident = call.args
        self.assertEqual(kind, redir.BULK)
        ep, status, length, stream, high = redir.DATA.unpack_from(body)
        return ep, status, length, stream, high, body[redir.DATA.size:], ident

    def test_delayed_reply_is_sent_only_after_deadline(self):
        backend = self.start()
        self.bulk(1, 2, 100, b"\x01\x02")
        backend.send.reset_mock()
        self.bulk(0x82, 3, 101, stream=9)
        backend.send.assert_not_called()
        self.assertAlmostEqual(backend.remaining(), 0.025)
        self.assertEqual(backend.replay.events[-1]["result"], "pending")
        backend.service(self.clock.now + 0.024)
        backend.send.assert_not_called()
        self.clock.advance(25)
        with redirect_stdout(io.StringIO()):
            backend.service()
        ep, status, length, stream, high, data, ident = self.reply(backend.send.call_args)
        self.assertEqual((ep, status, length, stream, high, data, ident),
                         (0x82, 0, 3, 9, 0, b"\xaa\xbb\xcc", 101))
        self.assertEqual(backend.replay.events[-1]["result"], "ok")
        self.assertEqual(backend.replay.events[-1]["elapsed_ms"], 25)
        self.assertIsNone(backend.remaining())

    def test_cancel_by_id_and_reset_guard(self):
        backend = self.start()
        self.bulk(1, 2, 100, b"\x01\x02")
        self.bulk(0x82, 3, 101)
        self.clock.advance(25)
        with redirect_stdout(io.StringIO()):
            backend.service()
        backend.send.reset_mock()
        self.bulk(0x82, 2, 102)
        backend.send.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "bus reset"):
            backend.handle(redir.RESET, 0, b"")
        with self.assertRaisesRegex(RuntimeError, "cancellation"):
            backend.handle(redir.CANCEL, 999, b"")
        self.assertEqual(backend.replay.events[-1]["result"], "pending")
        with redirect_stdout(io.StringIO()):
            backend.handle(redir.CANCEL, 102, b"")
        backend.send.assert_not_called()
        self.assertEqual(backend.replay.events[-1]["result"], "timeout_cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancellation"):
            backend.handle(redir.CANCEL, 102, b"")
        self.assertIsNone(backend.remaining())

    def test_idle_requests_are_held_and_removal_cleans_them(self):
        backend = self.start(IDLE)
        self.bulk(1, 2, 200, b"\x01\x02")
        self.bulk(0x82, 64, 201)
        backend.send.reset_mock()
        self.bulk(0x82, 8, 202)
        self.bulk(0x82, 8, 203)
        backend.send.assert_not_called()
        self.assertEqual(backend.replay.index, 2)
        with self.assertRaisesRegex(RuntimeError, "bus reset"):
            backend.handle(redir.RESET, 0, b"")
        with self.assertRaisesRegex(RuntimeError, "max_pending"), redirect_stdout(io.StringIO()):
            self.bulk(0x82, 8, 204)
        with redirect_stdout(io.StringIO()):
            backend.handle(redir.CANCEL, 202, b"")
        self.assertEqual(backend.replay.events[2]["result"], "idle_cancelled")
        backend.send.reset_mock()
        with redirect_stdout(io.StringIO()):
            backend.remove()
        self.assertEqual(backend.replay.events[3]["result"], "idle_disconnected")
        self.assertEqual(backend.send.call_args.args[0], redir.DISCONNECT)
        self.assertFalse(backend.replay.pending)
        with redirect_stdout(io.StringIO()):
            backend.handle(redir.CANCEL, 203, b"")
        self.assertEqual(backend.replay.events[3]["result"], "idle_disconnected")
        with redirect_stdout(io.StringIO()):
            backend.plug()
        self.assertEqual(backend.replay.cycle, 2)
        self.assertFalse(backend.replay.pending)
        self.bulk(1, 2, 300, b"\x01\x02")
        self.bulk(0x82, 64, 301)
        with self.assertRaisesRegex(RuntimeError, "missing idle IN"):
            backend.replay.complete()
        self.bulk(0x82, 8, 302)
        backend.replay.complete()

    def test_delayed_cancel_and_duplicate_pending_id(self):
        raw = HEAD + b'''[[step]]
label = "Delayed only"
endpoint = 0x82
data = "aa bb"
delay_ms = 30
'''
        backend = self.start(raw)
        self.bulk(0x82, 2, 2)
        with self.assertRaisesRegex(RuntimeError, "duplicate pending"):
            self.bulk(0x82, 2, 2)
        with redirect_stdout(io.StringIO()):
            backend.handle(redir.CANCEL, 2, b"")
        backend.send.assert_not_called()
        self.assertEqual(backend.replay.events[-1]["result"], "cancelled")
        self.clock.advance(30)
        with redirect_stdout(io.StringIO()):
            backend.service()
        backend.send.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "cancelled early"):
            backend.replay.complete()

    def test_wrong_idle_endpoint_and_length_are_not_swallowed(self):
        backend = self.start(IDLE)
        self.bulk(1, 2, 1, b"\x01\x02")
        self.bulk(0x82, 64, 2)
        with self.assertRaisesRegex(RuntimeError, "expected length 8"):
            self.bulk(0x82, 9, 4)
        with self.assertRaisesRegex(RuntimeError, "unexpected transfer"):
            self.bulk(0x83, 8, 5)
        with self.assertRaisesRegex(RuntimeError, "unexpected transfer"):
            self.bulk(1, 0, 6, b"")
        self.assertFalse(backend.replay.pending)


if __name__ == "__main__":
    unittest.main()
