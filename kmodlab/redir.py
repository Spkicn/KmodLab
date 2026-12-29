# SPDX-License-Identifier: GPL-2.0-only
"""USB 2.0 high-speed device on the private QEMU usb-redir chardev."""
import json
import selectors
import socket
import time
from struct import Struct, error as StructError, pack

from . import __version__, async_usb
from .model import Replay, Setup

# usbredirproto.h packet numbers and negotiated capabilities.
HELLO, CONNECT, DISCONNECT, RESET, INTERFACES, ENDPOINTS = range(6)
SET_CONFIG, GET_CONFIG, CONFIG, SET_ALT, GET_ALT, ALT = range(6, 12)
CANCEL, DISCONNECTED, CONTROL, BULK = 21, 24, 100, 101
VERSION, ACK, MAX_PACKET, ID64, LENGTH32 = 2, 8, 16, 32, 64
CAPS = VERSION | ACK | MAX_PACKET | ID64 | LENGTH32
SHORT = Struct("<III")
LONG = Struct("<IIQ")
CTRL = Struct("<BBBBHHH")
DATA = Struct("<BBHIH")
STALL = 4


def descriptors(model):
    vid, pid = (int(x, 16) for x in model.identity.split(":"))
    device = pack("<BBHBBBBHHHBBBB", 18, 1, 0x0200, 0, 0, 0, 64, vid, pid, 0x0100, 0, 0, 0, 1)
    count = len(model.endpoints)
    config = pack("<BBHBBBBB", 9, 2, 18 + 7 * count, 1, 1, 0, 0x80, 50)
    config += bytes([9, 4, 0, 0, count, 0xff, 0, 0, 0])
    config += b"".join(pack("<BBBBHB", 7, 5, ep, 2, 512, 0) for ep in model.endpoints)
    return {0x0100: device, 0x0200: config}


class Backend:
    def __init__(self, model, work, out, clock=None):
        self.clock = time.monotonic if clock is None else clock
        self.replay = Replay(model, clock=self.clock)
        self.batch = async_usb.Batch(self.replay) if model.batch else None
        self.desc = descriptors(model)
        self.path = work / "device.sock"
        self.out = out
        self.stream = None
        self.buffer = bytearray()
        self.header = SHORT
        self.configuration = 0
        self.streams = {}
        self.endpoint = socket.socket(socket.AF_UNIX)
        try:
            self.endpoint.bind(str(self.path))
            self.endpoint.listen(1)
            self.endpoint.settimeout(5)
        except OSError:
            self.endpoint.close()
            raise

    def connect(self, selector):
        self.stream, _ = self.endpoint.accept()
        self.stream.settimeout(3)
        selector.register(self.stream, selectors.EVENT_READ)
        self.send(HELLO, pack("<64sI", f"KmodLab {__version__}".encode(), CAPS))

    def close(self):
        if self.stream:
            self.stream.close()
        self.endpoint.close()
        self.path.unlink(missing_ok=True)
        summary = self.replay.summary()
        if self.batch:
            summary["async"] = self.batch.summary()
        (self.out / "protocol.json").write_text(json.dumps(summary, indent=2) + "\n")

    def send(self, kind, body=b"", ident=0):
        self.stream.sendall(self.header.pack(kind, len(body), ident) + body)

    def plug(self):
        self.replay.begin()
        if self.batch:
            self.batch.start()
        self.configuration = 0
        model = self.replay.model
        vid, pid = (int(x, 16) for x in model.identity.split(":"))
        self.send(INTERFACES, pack("<I32s32s32s32s", 1, b"", b"\xff", b"", b""))
        kinds = bytearray([255] * 32)
        sizes = [0] * 32
        for i in (0, 16):
            kinds[i], sizes[i] = 0, 64
        for ep in model.endpoints:
            i = (ep & 15) + (16 if ep & 128 else 0)
            kinds[i], sizes[i] = 2, 512
        self.send(ENDPOINTS, bytes(kinds) + bytes(64) + pack("<32H", *sizes))
        self.send(CONNECT, pack("<BBBBHHH", 2, 0, 0, 0, vid, pid, 0x100))

    def remove(self):
        self.replay.complete()
        if self.batch:
            self.batch.remove()
        else:
            self.replay.disconnect()
        self.streams.clear()
        self.send(DISCONNECT)

    def remaining(self):
        deadline = self.replay.next_deadline()
        return None if deadline is None else max(0.0, deadline - self.clock())

    def service(self, now=None):
        # Drain due monotonic deadlines; the guest selector wakes at remaining().
        now = self.clock() if now is None else now
        for ident, step, event in self.replay.service(now):
            stream = self.streams.pop(ident, 0)
            self.send(BULK, self.bulk_reply(step.endpoint, step, stream), ident)
            self.log_event(event, step, len(step.data), f" after {event['elapsed_ms']} ms")

    @staticmethod
    def bulk_reply(ep, step, stream=0):
        actual = 0 if step.stall else len(step.data)
        response = DATA.pack(ep, STALL if step.stall else 0, actual, stream, 0)
        return response + (step.data if ep & 128 and not step.stall else b"")

    def read(self, selector):
        chunk = self.stream.recv(65536)
        if not chunk:
            selector.unregister(self.stream)
            return
        self.buffer.extend(chunk)
        while len(self.buffer) >= self.header.size:
            kind, length, ident = self.header.unpack_from(self.buffer)
            if length > 1048576:
                raise RuntimeError("Model transport frame exceeds 1 MiB.")
            end = self.header.size + length
            if len(self.buffer) < end:
                return
            body = bytes(self.buffer[self.header.size:end])
            del self.buffer[:end]
            try:
                self.handle(kind, ident, body)
            except (StructError, IndexError) as exc:
                raise RuntimeError(f"Malformed usbredir frame {kind}.") from exc

    def handle(self, kind, ident, body):
        if kind == HELLO:
            if self.header is LONG:
                raise RuntimeError("Duplicate usbredir greeting.")
            if len(body) < 68 or int.from_bytes(body[64:68], "little") & CAPS != CAPS:
                raise RuntimeError("QEMU lacks the required usbredir capabilities.")
            self.header = LONG
            self.plug()
        elif self.header is SHORT:
            raise RuntimeError("Expected a usbredir greeting first.")
        elif kind == RESET:
            if self.batch and self.batch.pending:
                self.replay.fail("bus reset with pending async requests")
            if self.replay.pending:
                self.replay.fail("bus reset with pending timed or idle requests")
            self.configuration = 0
            self.replay.halted.clear()
        elif kind in (SET_CONFIG, GET_CONFIG):
            if kind == SET_CONFIG:
                self.configuration = body[0]
            self.send(CONFIG, bytes([0, self.configuration]), ident)
        elif kind in (SET_ALT, GET_ALT):
            self.send(ALT, bytes([0, 0, 0]), ident)
        elif kind == CONTROL:
            ep, req, mode, _, value, index, size = CTRL.unpack_from(body)
            if mode & 0x60 == 0x40 and self.replay.model.vendor:
                step = self.replay.control(Setup(mode, req, value, index), size, body[CTRL.size:])
                count = 0 if step.stall else len(step.data)
                status = STALL if step.stall else 0
                response = CTRL.pack(ep, req, mode, status, value, index, count)
                self.send(CONTROL, response + (step.data if mode & 128 else b""), ident)
                self.log_transfer(step, count)
                return
            answer = None
            if req == 6 and mode == 0x80:
                answer = self.desc.get(value)
            elif req == 0 and mode in (0x80, 0x81, 0x82):
                answer = bytes([int(mode == 0x82 and index in self.replay.halted), 0])
            elif req == 1 and mode == 2 and value == 0 and index in self.replay.model.endpoints:
                self.replay.clear_halt(index)
                answer = b""
            status = STALL if answer is None else 0
            data = (answer or b"")[:size]
            self.send(CONTROL, CTRL.pack(ep, req, mode, status, value, index, len(data)) + data, ident)
        elif kind == BULK:
            ep, _, low, stream, high = DATA.unpack_from(body)
            length = low + (high << 16)
            step = self.replay.transfer(ep, length, body[DATA.size:], ident=ident)
            response = self.bulk_reply(ep, step, stream)
            if self.batch:
                for key, reply in self.batch.accept(ident, response):
                    self.send(BULK, reply, key)
                print(f"Async {self.replay.cycle}.{self.replay.index} {step.label} "
                      f"pending={len(self.batch.pending)} phase={self.batch.phase}", flush=True)
            elif ident in self.replay.pending:
                self.streams[ident] = stream
                self.log_event(self.replay.events[-1], step, 0, " pending")
            else:
                self.send(BULK, response, ident)
                self.log_transfer(step, 0 if step.stall else len(step.data))
        elif kind == CANCEL and self.batch:
            self.batch.cancel(ident)
        elif kind == CANCEL and self.replay.model.timed:
            cancelled = self.replay.cancel(ident)
            if cancelled:
                self.streams.pop(ident, None)
                result, step, event = cancelled
                self.log_event(event, step, 0, f" {result} cancelled")
        elif kind not in (CANCEL, DISCONNECTED):
            raise RuntimeError(f"Unsupported usbredir packet type {kind}.")

    def log_transfer(self, step, count):
        pipe = "CONTROL" if step.control else "BULK"
        state = f" {step.state} -> {step.target}" if step.state else ""
        print(f"Model {self.replay.cycle}.{self.replay.index} {step.label} "
              f"{pipe} {step.direction} {count} bytes{' STALL' if step.stall else ''}{state}", flush=True)

    def log_event(self, event, step, count, suffix):
        pipe = "CONTROL" if step.control else "BULK"
        print(f"Model {event['cycle']}.{event['step']} {step.label} "
              f"{pipe} {step.direction} {count} bytes{suffix}", flush=True)
