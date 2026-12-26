# SPDX-License-Identifier: GPL-2.0-only
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from kmodlab import async_usb, diagnostics, model, project, redir, report, scaffold, usb

ROOT = Path(__file__).resolve().parents[1] / "examples/async"
RAW = (ROOT / "timeout.toml").read_bytes()
SPEC = model.parse(RAW)
PLAIN = model.load(ROOT / "device.toml")
AUDIT = "KML_ASYNC_AUDIT 1 4 4 6 6 2 1"


class SchemaTests(unittest.TestCase):
    def test_generated_scenarios(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "demo-async"
            cfg = scaffold.create(folder, "async")
            self.assertEqual(project.parse(cfg).name, "demo_async")
            for file in ("device.toml", "timeout.toml", "mismatch.toml"):
                self.assertEqual(model.load(folder / file), model.load(ROOT / file))

    def test_invalid_batch(self):
        for old, new in [
            (b"[async]", b"[async]\nwait = 1"),
            (b"[async]", b"[registers]\n[async]"),
            (b"timeout_endpoint = 0x84", b"timeout_endpoint = 3"),
            (b"timeout_endpoint = 0x84", b"timeout_endpoint = true"),
            (b"disconnect_endpoint = 0x82", b"disconnect_endpoint = 0x85"),
            (b"disconnect_endpoint = 0x82", b""),
            (b"endpoint = 0x01", b"endpoint = 0x03"),
            (b"endpoint = 0x01", b"endpoint = 0x01\nstall = true"),
            (b"endpoint = 0x01", b"control = {type=0x40,request=1}"),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                model.parse(RAW.replace(old, new, 1))

    def test_only_virtual_async_can_cycle(self):
        for value in (0, 33, True, -1):
            with self.assertRaises(ValueError):
                usb.Options(model=SPEC, cycles=value)
        for device in ({"identity": "1234:1234"}, {"tablet": True}, {"model": SPEC, "replug": True}):
            with self.assertRaises(ValueError):
                usb.Options(**device, cycles=2)
        self.assertEqual(usb.Options(model=SPEC, replug=True).sessions, 2)
        self.assertEqual(usb.Options(model=SPEC, cycles=32).markers().count("KML_USB_REMOVE"), 32)


class BatchTests(unittest.TestCase):
    def start(self, spec=SPEC):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        backend = redir.Backend(spec, path, path)
        self.addCleanup(backend.close)
        backend.header = redir.LONG
        backend.send = Mock()
        backend.plug()
        backend.send.reset_mock()
        self.backend = backend
        self.batch = backend.batch
        self.ids = {s.endpoint: 2**45 + s.endpoint for s in spec.steps}

    def dispatch(self, ep, ident=None):
        step = next(s for s in SPEC.steps if s.endpoint == ep)
        body = redir.DATA.pack(ep, 0, len(step.data), 0, 0)
        with redirect_stdout(io.StringIO()):
            self.backend.handle(redir.BULK, ident or self.ids[ep], body + (b"" if ep & 128 else step.data))

    def collect(self):
        for ep in (132, 3, 130):
            self.dispatch(ep)
            self.backend.send.assert_not_called()
        self.dispatch(1)

    def test_arbitrary_arrival_and_reverse_replies(self):
        self.start(PLAIN)
        self.collect()
        calls = self.backend.send.call_args_list
        self.assertEqual([c.args[2] for c in calls], [self.ids[e] for e in (1, 130, 3, 132)])
        self.assertEqual(calls[1].args[1][redir.DATA.size:], SPEC.steps[1].data)
        self.assertEqual(calls[0].args[1][redir.DATA.size:], b"")
        self.assertEqual(self.batch.session["peak_pending"], 4)
        self.dispatch(130, 99)
        self.backend.remove()
        self.assertEqual(self.batch.phase, "removed")
        self.assertFalse(self.batch.pending)
        self.backend.plug()
        self.assertEqual(self.backend.replay.cycle, 2)
        self.assertEqual(self.batch.phase, "collect")

    def test_timeout_cancel_retry_disconnect(self):
        self.start()
        self.collect()
        self.assertEqual(len(self.backend.send.call_args_list), 3)
        self.assertEqual(list(self.batch.pending), [self.ids[132]])
        self.backend.handle(redir.CANCEL, self.ids[132], b"")
        self.dispatch(132, 50)
        self.assertEqual(self.backend.send.call_args.args[2], 50)
        self.dispatch(130, 51)
        self.assertEqual(self.backend.send.call_args.args[2], 50)
        self.backend.remove()
        self.backend.handle(redir.CANCEL, 51, b"")
        events = self.backend.replay.events
        self.assertEqual([e["result"] for e in events], ["cancelled"] + ["ok"] * 4 + ["disconnected"])
        self.assertEqual([events[i]["bytes"] for i in (0, 5)], [0, 0])
        self.assertEqual(self.batch.summary()["pending"], 0)
        self.assertNotIn("a1 a2", json.dumps(self.backend.replay.summary()))

    def test_duplicate_endpoint(self):
        self.start()
        self.dispatch(1)
        with self.assertRaisesRegex(RuntimeError, "duplicate batch"):
            self.dispatch(1)

    def test_duplicate_transfer_id(self):
        self.start()
        self.dispatch(1)
        with self.assertRaisesRegex(RuntimeError, "duplicate pending"):
            self.dispatch(3, self.ids[1])

    def test_retry_before_cancellation_fails(self):
        self.start()
        self.collect()
        with self.assertRaisesRegex(RuntimeError, "during timeout"):
            self.dispatch(132, 11)

    def test_wrong_cancel_id(self):
        self.start()
        self.collect()
        with self.assertRaisesRegex(RuntimeError, "cancellation"):
            self.backend.handle(redir.CANCEL, self.ids[1], b"")

    def test_no_silent_reset_or_early_removal(self):
        self.start()
        self.dispatch(1)
        with self.assertRaisesRegex(RuntimeError, "bus reset"):
            self.backend.handle(redir.RESET, 0, b"")
        with self.assertRaisesRegex(RuntimeError, "outstanding read"):
            self.batch.remove()
        with self.assertRaisesRegex(RuntimeError, "not drained"):
            self.batch.start()


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.opts = usb.Options(model=SPEC, cycles=2)
        self.cfg = replace(project.parse(ROOT / "kmodlab.toml"), usb=self.opts)
        self.log = "\n".join(["KML_KERNEL release", "KML_LOADED labasync",
                              *self.opts.markers(), "KML_CHECKS_DONE"])

    def verify(self, serial):
        project.validate_log(serial, "release", self.cfg, ["labasync"])

    def test_every_cycle_must_unload(self):
        self.verify(self.log)
        for marker in ("KML_UNLOADED 1", "KML_UNLOADED 2", "KML_ASYNC_NEXT 2", "KML_USB_ABSENT"):
            with self.subTest(marker=marker), self.assertRaises(RuntimeError):
                self.verify(self.log.replace(marker, "", 1))

    def test_imbalances(self):
        for i, name in enumerate(async_usb.FIELDS):
            parts = AUDIT.split()
            parts[2 + i] = "0"
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, name):
                self.verify(self.log.replace(AUDIT, " ".join(parts)))

    def test_missing_duplicate_malformed(self):
        for text in ("", AUDIT + "\n" + AUDIT, AUDIT + " extra"):
            with self.assertRaisesRegex(RuntimeError, "audit"):
                self.verify(self.log.replace(AUDIT, text))

    def test_kernel_faults_after_teardown(self):
        for message in ("KASAN: invalid access", "KMSAN: error", "refcount_t: underflow",
                        "kmemleak: 1 new suspected memory leak"):
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, "Guest failure"):
                self.verify(self.log + "\n" + message)

    def test_partial_audit_and_escaping(self):
        host = {"pending": 1, "phase": "armed", "sessions": [{"cycle": 1, "peak_pending": 4}]}
        info = async_usb.evidence(SPEC.batch, 2, "", host)
        self.assertIsNone(info["sessions"][0]["driver"])
        self.assertEqual(info["unloaded"], 0)
        info["scope"] = "<script>"
        self.assertIn("&lt;script&gt;", report.async_report(info))

    def test_regenerate_offline(self):
        host = {"pending": 0, "phase": "removed", "sessions": [{"cycle": 1, "peak_pending": 4}]}
        info = async_usb.evidence(SPEC.batch, 1, self.log, host)
        self.assertTrue(info["sessions"][0]["counts_match"])
        self.assertEqual(info["unloaded"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            status = dict(module="labasync", status="passed", action="test", stage="done")
            status["async"] = info
            diagnostics.analyze(folder, status)
            self.assertEqual(json.loads((folder / "async.json").read_text()), info)
            self.assertIn("Asynchronous USB", (folder / "report.html").read_text())
