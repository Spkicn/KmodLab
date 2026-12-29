# SPDX-License-Identifier: GPL-2.0-only
"""Declarative USB 2.0 devices, register access and deterministic transfer scenarios."""
import hashlib
import re
import time
import tomllib
from dataclasses import dataclass, replace

from . import async_usb, ethernet

MAX_MODEL_BYTES = 8 * 1024 * 1024
MAX_TRANSFERS = 2048
DEFAULT_MAX_TRANSFERS = 256
MAX_DELAY_MS = 30000
MAX_IDLE_PENDING = 2048


@dataclass(frozen=True)
class Setup:
    type: int
    request: int
    value: int = 0
    index: int = 0

    def describe(self):
        return (f"bmRequestType=0x{self.type:02x} bRequest=0x{self.request:02x} "
                f"wValue=0x{self.value:04x} wIndex=0x{self.index:04x}")


@dataclass(frozen=True)
class Step:
    label: str
    endpoint: int
    data: bytes
    stall: bool
    control: Setup | None = None
    length: int | None = None
    register: str = ""
    state: str = ""
    target: str = ""
    delay_ms: int | None = None
    timeout: bool = False

    @property
    def direction(self):
        return "IN" if self.endpoint & 0x80 else "OUT"


@dataclass(frozen=True)
class IdleIn:
    endpoint: int
    length: int = 2048
    max_pending: int = 32


@dataclass(frozen=True)
class Model:
    name: str
    identity: str
    endpoints: tuple[int, ...]
    steps: tuple[Step, ...]
    digest: str
    registers: tuple[tuple[str, bytes], ...] = ()
    initial: str = ""
    final: str = ""
    network: ethernet.Ethernet | None = None
    batch: async_usb.Plan | None = None
    max_transfers: int = DEFAULT_MAX_TRANSFERS
    idle: IdleIn | None = None

    @property
    def vendor(self):
        return any(step.control for step in self.steps)

    @property
    def idle_in(self):
        return self.idle

    @property
    def timed(self):
        return bool(self.idle or any(step.delay_ms is not None or step.timeout for step in self.steps))

    @property
    def scheduled(self):
        return self.timed or self.max_transfers != DEFAULT_MAX_TRANSFERS


def fields(table, allowed, label):
    if not isinstance(table, dict):
        raise ValueError(f"{label} must be a TOML table.")
    extra = table.keys() - allowed
    if extra:
        raise ValueError(f"Unknown {label} fields: {', '.join(sorted(extra))}")


def endpoint(value):
    if type(value) is not int or not (1 <= value <= 15 or 129 <= value <= 143):
        raise ValueError("Use a bulk endpoint address in 0x01..0x0f or 0x81..0x8f.")
    return value


def name(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,62}", value):
        raise ValueError(f"Invalid {field}. Use a short descriptive ASCII name.")
    return value


def hex_data(raw, field):
    try:
        data = bytes.fromhex(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{field} needs a hexadecimal data string.") from None
    if len(data) > 65535:
        raise ValueError(f"{field} exceeds 65535 bytes.")
    return data


def unsigned(value, maximum, label):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{label} must be an integer in 0..{maximum}.")
    return value


def setup_packet(table, label):
    fields(table, {"type", "request", "value", "index"}, f"{label} control")
    mode = unsigned(table.get("type"), 255, "control.type")
    if mode not in (0x40, 0x41, 0x42, 0xc0, 0xc1, 0xc2):
        raise ValueError(f"{label} requires a vendor device, interface or endpoint request.")
    return Setup(mode, unsigned(table.get("request"), 255, "control.request"),
                 unsigned(table.get("value", 0), 65535, "control.value"),
                 unsigned(table.get("index", 0), 65535, "control.index"))


def idle_in(table, ports):
    fields(table, {"endpoint", "length", "max_pending"}, "idle_in")
    if "endpoint" not in table:
        raise ValueError("idle_in.endpoint is required.")
    ep = table["endpoint"]
    if type(ep) is not int or ep not in ports or not ep & 128:
        raise ValueError("idle_in.endpoint must be a declared bulk IN endpoint.")
    length = table.get("length", 2048)
    if type(length) is not int or not 1 <= length <= 65535:
        raise ValueError("idle_in.length must be an integer in 1..65535.")
    max_pending = table.get("max_pending", 32)
    if type(max_pending) is not int or not 1 <= max_pending <= MAX_IDLE_PENDING:
        raise ValueError(f"idle_in.max_pending must be an integer in 1..{MAX_IDLE_PENDING}.")
    return IdleIn(ep, length, max_pending)


def parse_step(item, i, ports, registers, machine):
    kind = "Rule" if machine else "Step"
    where = f"{kind} {i}"
    allowed = {"label", "endpoint", "control", "length", "data", "register", "stall"}
    fields(item, allowed | ({"state", "next"} if machine else {"delay_ms", "timeout"}), where)
    label = name(item.get("label", where), f"{where} label")
    state = name(item.get("state"), f"{where} state") if machine else ""
    target = name(item.get("next", state), f"{where} next") if machine else ""
    if ("endpoint" in item) == ("control" in item):
        raise ValueError(f"{where} needs exactly one endpoint or control table.")
    control = None
    if "control" in item:
        control = setup_packet(item["control"], where)
        ep = control.type & 0x80
    else:
        ep = endpoint(item["endpoint"])
        if ep not in ports:
            raise ValueError(f"{where} uses undeclared endpoint 0x{ep:02x}.")
    stall = item.get("stall", False)
    if type(stall) is not bool:
        raise ValueError(f"{where} stall must be true or false.")
    length = unsigned(item["length"], 65535, f"{where} length") if "length" in item else None
    delay_ms = None
    timeout = False
    if not machine:
        if "delay_ms" in item:
            value = item["delay_ms"]
            if type(value) is not int or not 1 <= value <= MAX_DELAY_MS:
                raise ValueError(f"{where} delay_ms must be an integer in 1..{MAX_DELAY_MS}.")
            delay_ms = value
        if "timeout" in item:
            if type(item["timeout"]) is not bool:
                raise ValueError(f"{where} timeout must be true or false.")
            timeout = item["timeout"]
        if delay_ms is not None and timeout:
            raise ValueError(f"{where} delay_ms and timeout=true are mutually exclusive.")
        if delay_ms is not None or timeout:
            if control is not None or not ep & 128:
                raise ValueError(f"{where} delay_ms and timeout require a bulk IN step.")
            if stall:
                raise ValueError(f"{where} delay_ms and timeout cannot stall.")
    register = ""
    data = b""
    if "register" in item:
        register = name(item["register"], f"{where} register")
        if register not in registers or "data" in item or stall:
            raise ValueError(f"{where} needs a declared register without data or stall.")
    elif stall and ep & 128:
        if "data" in item:
            raise ValueError(f"{where} cannot provide data for a stalled IN.")
    else:
        data = hex_data(item.get("data"), where)
    width = len(registers[register]) if register else len(data)
    if length is not None and (length < width or (not ep & 128 and length != width)):
        raise ValueError(f"{where} length conflicts with the transfer width.")
    return Step(label, ep, data, stall, control, length, register, state, target, delay_ms, timeout)


def validate_graph(steps, initial, final):
    keys = set()
    edges = {}
    for step in steps:
        key = (step.state, step.endpoint, step.control)
        if key in keys:
            raise ValueError(f"Ambiguous rule in state {step.state}: {step.label}.")
        keys.add(key)
        edges.setdefault(step.state, set()).add(step.target)

    def walk(start, graph):
        seen = {start}
        pending = [start]
        while pending:
            for target in graph.get(pending.pop(), ()):
                if target not in seen:
                    seen.add(target)
                    pending.append(target)
        return seen

    reachable = walk(initial, edges)
    if final not in reachable:
        raise ValueError(f"Unreachable final state {final}.")
    unused = edges.keys() - reachable
    if unused:
        raise ValueError(f"Unreachable rule state {min(unused)}.")
    reverse = {}
    for step in steps:
        reverse.setdefault(step.target, set()).add(step.state)
    dead = reachable - walk(final, reverse)
    if dead:
        raise ValueError(f"State {min(dead)} has no path to {final}.")


def parse(raw):
    # Bound parser input even when callers bypass load().
    if len(raw) > MAX_MODEL_BYTES:
        raise ValueError(f"A model must fit in {MAX_MODEL_BYTES // 1048576} MiB.")
    doc = tomllib.loads(raw.decode("utf-8"))
    fields(doc, {"device", "step", "registers", "machine", "rule", "ethernet", "async", "idle_in"}, "model")
    device = doc.get("device", {})
    fields(device, {"name", "id", "endpoints", "max_transfers"}, "device")
    title = name(device.get("name"), "device.name")
    identity = device.get("id")
    if not isinstance(identity, str) or not re.fullmatch(r"[a-fA-F0-9]{4}:[a-fA-F0-9]{4}", identity):
        raise ValueError("device.id must use VID:PID notation.")
    ports = device.get("endpoints")
    if not isinstance(ports, list) or len(ports) > 30:
        raise ValueError("Supply 0 to 30 device.endpoints.")
    ports = tuple(map(endpoint, ports))
    if len(set(ports)) != len(ports):
        raise ValueError("Duplicate bulk endpoint.")
    max_transfers = DEFAULT_MAX_TRANSFERS
    if "max_transfers" in device:
        value = device["max_transfers"]
        if type(value) is not int or not 1 <= value <= MAX_TRANSFERS:
            raise ValueError(f"device.max_transfers must be an integer in 1..{MAX_TRANSFERS}.")
        max_transfers = value
    linear = not ({"machine", "ethernet", "async"} & doc.keys())
    if not linear and "max_transfers" in device:
        raise ValueError("device.max_transfers requires a linear [[step]] model.")
    if "idle_in" in doc and not linear:
        raise ValueError("[idle_in] requires a linear [[step]] model without [machine], [async] or [ethernet].")
    if "ethernet" in doc:
        if doc.keys() - {"device", "ethernet"}:
            raise ValueError("Ethernet models cannot mix with other scenarios.")
        net = ethernet.parse(doc["ethernet"], ports)
        steps = tuple(Step(label, ep, data, False) for label, ep, data in net.exchanges())
        return Model(title, identity.lower(), ports, steps, hashlib.sha256(raw).hexdigest(), network=net)
    if "async" in doc and doc.keys() - {"device", "async", "step"}:
        raise ValueError("Async models require only device, async and step tables.")
    registers = doc.get("registers", {})
    if not isinstance(registers, dict) or len(registers) > 64:
        raise ValueError("Use a [registers] table with at most 64 entries.")
    values = {}
    for key, value in registers.items():
        name(key, "register name")
        values[key] = hex_data(value, f"Register {key}")
        if not 1 <= len(values[key]) <= 256:
            raise ValueError(f"Register {key} must contain 1 to 256 bytes.")
    machine = "machine" in doc
    initial = final = ""
    if machine:
        config = doc["machine"]
        fields(config, {"initial", "final"}, "machine")
        initial = name(config.get("initial"), "machine.initial")
        final = name(config.get("final"), "machine.final")
    if ("rule" in doc) != machine or (machine and "step" in doc):
        raise ValueError("Use [[step]] or [machine] with [[rule]], never both.")
    kind = "rule" if machine else "step"
    sequence = doc.get(kind)
    limit = DEFAULT_MAX_TRANSFERS if machine else max_transfers
    if not isinstance(sequence, list) or not 1 <= len(sequence) <= limit:
        raise ValueError(f"Supply 1 to {limit} [[{kind}]] entries.")
    steps = tuple(parse_step(item, i, ports, values, machine) for i, item in enumerate(sequence, 1))
    if "async" in doc:
        if any(step.delay_ms is not None or step.timeout for step in steps):
            raise ValueError("delay_ms and timeout require linear [[step]] models.")
        batch = async_usb.parse(doc["async"], steps)
        by_ep = {step.endpoint: step for step in steps}
        if batch.timeout:
            steps += (replace(by_ep[batch.timeout], label="Retry read"),)
        steps += (replace(by_ep[batch.disconnect], label="Read during disconnect", data=b""),)
        return Model(title, identity.lower(), ports, steps, hashlib.sha256(raw).hexdigest(), batch=batch)
    if machine:
        validate_graph(steps, initial, final)
    idle = idle_in(doc["idle_in"], ports) if "idle_in" in doc else None
    if idle and len(sequence) >= max_transfers:
        raise ValueError("device.max_transfers must exceed the required steps with [idle_in].")
    return Model(title, identity.lower(), ports, steps, hashlib.sha256(raw).hexdigest(),
                 tuple(values.items()), initial, final, max_transfers=max_transfers, idle=idle)


def load(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_MODEL_BYTES + 1)
    if len(raw) > MAX_MODEL_BYTES:
        raise ValueError(f"A model must fit in {MAX_MODEL_BYTES // 1048576} MiB.")
    return parse(raw)


@dataclass
class _Pending:
    key: object
    step: Step
    event: dict
    kind: str
    started: float
    deadline: float | None = None


class Replay:
    def __init__(self, model, clock=None):
        self.model = model
        self.clock = time.monotonic if clock is None else clock
        self.cycle = 0
        self.index = 0
        self.count = 0
        self.events = []
        self.error = ""
        self.halted = {}
        self.recoveries = []
        self.state = model.initial
        self.registers = dict(model.registers)
        self.received = set()
        self.pending = {}
        self.failed_required = []
        self.idle_seq = 0
        # Run-wide maximum concurrent idle requests; begin() must not reset it.
        self.idle_peak = 0
        self.disconnected = False
        self._local = 0
        self.rules = {(s.state, s.endpoint, s.control): s for s in model.steps if s.state}

    def fail(self, detail):
        self.error = f"Cycle {self.cycle}, step {self.index + 1}: {detail}"
        raise RuntimeError(self.error)

    def begin(self):
        if self.cycle:
            self.complete()
            self._drop_idle()
        self.halted.clear()
        self.received.clear()
        self.state = self.model.initial
        self.registers = dict(self.model.registers)
        self.cycle += 1
        self.index = 0
        self.count = 0
        self.idle_seq = 0
        self.disconnected = False
        self._local = 0
        self.pending.clear()
        self.failed_required.clear()

    def _drop_idle(self):
        for key, pending in list(self.pending.items()):
            if pending.kind != "idle":
                continue
            self.pending.pop(key)
            pending.event.update(result="idle_disconnected", bytes=0)

    def clear_halt(self, ep):
        if ep in self.halted:
            self.recoveries.append({"cycle": self.cycle, "stall_step": self.halted.pop(ep),
                                    "after_step": self.index, "endpoint": f"0x{ep:02x}"})

    def control(self, setup, length, payload):
        return self.transfer(setup.type & 0x80, length, payload, setup)

    def select(self, ep, control):
        request = control.describe() if control else f"endpoint 0x{ep:02x}"
        if not self.cycle:
            self.fail(f"unexpected transfer on {request} before session start")
        if self.model.initial:
            if self.index >= DEFAULT_MAX_TRANSFERS:
                self.fail(f"unexpected transfer on {request} ({DEFAULT_MAX_TRANSFERS} transfers per session limit)")
            step = self.rules.get((self.state, ep, control))
            if not step:
                self.fail(f"no rule in state {self.state} for {request}")
            return step
        if self.count >= self.model.max_transfers:
            self.fail(f"unexpected transfer on {request} ({self.model.max_transfers} transfers per session limit)")
        if self.failed_required:
            self.fail(f"{self.failed_required[0]}: required step was cancelled")
        timed = [item.kind for item in self.pending.values() if item.kind in ("delay", "timeout")]
        if self.index == len(self.model.steps):
            idle = self.model.idle
            if idle and not self.model.batch and control is None and ep == idle.endpoint:
                if timed:
                    self.fail("Idle IN before required timed steps completed")
                return Step("Idle IN", ep, b"", False, None, idle.length)
            self.fail(f"unexpected transfer on {request}")
        # A withheld read has not reached its expected outcome until CANCEL arrives.
        # Delayed completions may overlap, but a timeout gates the explicit retry step.
        if "timeout" in timed:
            self.fail(f"out-of-order transfer on {request} while a timed request is pending")
        if self.model.batch and self.index < self.model.batch.width:
            for item in self.model.steps[:self.model.batch.width]:
                if item.endpoint == ep and ep not in self.received and control is None:
                    return item
            self.fail(f"unexpected or duplicate batch endpoint 0x{ep:02x}")
        step = self.model.steps[self.index]
        if control != step.control or ep != step.endpoint:
            expected = step.control.describe() if step.control else f"endpoint 0x{step.endpoint:02x}"
            actual = request if control else f"0x{ep:02x}"
            self.fail(f"{step.label}: expected {expected}, got {actual}")
        return step

    def transfer(self, ep, length, payload, control=None, ident=None):
        if ep in self.halted:
            self.fail(f"endpoint 0x{ep:02x} still halted, expected CLEAR_FEATURE")
        # usbredir IDs identify outstanding packets; only a live duplicate is invalid.
        if self.model.timed and ident is not None and ident in self.pending:
            self.fail("duplicate pending usbredir request ID")
        idle = (self.model.idle is not None and not self.model.initial and not self.model.batch
                and control is None and self.index == len(self.model.steps)
                and ep == self.model.idle.endpoint)
        step = self.select(ep, control)
        if idle and payload:
            self.fail("Idle IN: unexpected payload on a bulk IN request")
        if step.length is not None and length != step.length:
            self.fail(f"{step.label}: expected length {step.length}, got {length}")
        if step.register:
            current = self.registers[step.register]
            if step.direction == "OUT" and len(payload) != len(current):
                self.fail(f"{step.label}: register {step.register} requires {len(current)} bytes")
            step = replace(step, data=current if ep & 128 else payload)
        if step.direction == "OUT":
            if length != len(payload):
                self.fail(f"{step.label}: OUT declared {length} bytes, received {len(payload)}")
            if payload != step.data:
                offset = next((i for i, (a, b) in enumerate(zip(step.data, payload)) if a != b),
                              min(len(step.data), len(payload)))
                self.fail(f"{step.label}: OUT mismatch at byte {offset} "
                          f"(expected {len(step.data)} bytes, received {len(payload)})")
        elif payload or length < len(step.data):
            self.fail(f"{step.label}: IN needs {len(step.data)} bytes, driver requested {length}")
        if step.register and step.direction == "OUT":
            self.registers[step.register] = bytes(payload)
        if idle and sum(1 for item in self.pending.values() if item.kind == "idle") >= self.model.idle.max_pending:
            self.fail(f"Idle IN: max_pending {self.model.idle.max_pending} exceeded")
        if step.stall and not control:
            self.halted[ep] = self.index + 1
        scheduled = idle or step.delay_ms is not None or step.timeout
        if idle:
            self.idle_seq += 1
            event_step = len(self.model.steps) + self.idle_seq
            result, count = "pending", 0
        else:
            self.index += 1
            event_step = self.index
            if scheduled:
                result, count = "pending", 0
            else:
                result, count = ("stall" if step.stall else "ok"), (0 if step.stall else len(step.data))
        if self.model.batch:
            self.received.add(ep)
        self.count += 1
        event = {"cycle": self.cycle, "step": event_step, "label": step.label,
                 "endpoint": f"0x{ep:02x}", "direction": step.direction,
                 "bytes": count, "requested": length, "result": result}
        if control:
            event["control"] = {"type": control.type, "request": control.request,
                                "value": control.value, "index": control.index}
        if step.register:
            event["register"] = step.register
        if self.model.initial:
            event.update(state=self.state, next=step.target)
            self.state = step.target
        if idle:
            event["idle_in"] = True
        elif step.timeout:
            event["timeout"] = True
        elif step.delay_ms is not None:
            event["delay_ms"] = step.delay_ms
        if scheduled and ident is not None:
            event["request_id"] = ident
        self.events.append(event)
        if scheduled:
            kind = "idle" if idle else "timeout" if step.timeout else "delay"
            if ident is None:
                self._local += 1
                key = -self._local
            else:
                key = ident
            now = self.clock()
            deadline = now + step.delay_ms / 1000.0 if kind == "delay" else None
            self.pending[key] = _Pending(key, step, event, kind, now, deadline)
            if kind == "idle":
                current = sum(1 for item in self.pending.values() if item.kind == "idle")
                self.idle_peak = max(self.idle_peak, current)
        return step

    def next_deadline(self):
        return min((p.deadline for p in self.pending.values() if p.deadline is not None), default=None)

    def service(self, now=None):
        now = self.clock() if now is None else now
        due = sorted((p for p in self.pending.values()
                      if p.kind == "delay" and p.deadline is not None and now >= p.deadline),
                     key=lambda p: p.deadline)
        replies = []
        for pending in due:
            self.pending.pop(pending.key, None)
            event = pending.event
            event["result"] = "ok"
            event["bytes"] = len(pending.step.data)
            event["elapsed_ms"] = max(0, int(round((now - pending.started) * 1000)))
            replies.append((pending.key, pending.step, event))
        return replies

    def cancel(self, ident):
        if self.disconnected:
            return None
        pending = self.pending.get(ident)
        if pending is None:
            self.fail("unexpected or duplicate usbredir cancellation")
        self.pending.pop(ident)
        if pending.kind == "timeout":
            # A withheld read is confirmed only by the matching usbredir CANCEL id.
            pending.event.update(result="timeout_cancelled", bytes=0)
            return "timeout", pending.step, pending.event
        if pending.kind == "idle":
            pending.event.update(result="idle_cancelled", bytes=0)
            return "idle", pending.step, pending.event
        pending.event.update(result="cancelled", bytes=0)
        self.failed_required.append(pending.step.label)
        return "delay", pending.step, pending.event

    def disconnect(self):
        for key, pending in list(self.pending.items()):
            if pending.kind != "idle":
                self.fail(f"{pending.step.label}: pending transfer at disconnect")
            self.pending.pop(key)
            pending.event.update(result="idle_disconnected", bytes=0)
        self.disconnected = True

    def complete(self):
        if self.model.initial:
            if not self.index or self.state != self.model.final:
                self.fail(f"session ended in state {self.state}, expected {self.model.final} after activity")
            return
        if not self.cycle:
            self.fail(f"missing transfer for {self.model.steps[0].label}")
        if self.index != len(self.model.steps):
            self.fail(f"missing transfer for {self.model.steps[self.index].label}")
        for pending in self.pending.values():
            if pending.kind == "delay":
                self.fail(f"{pending.step.label}: delayed completion not observed")
            if pending.kind == "timeout":
                self.fail(f"{pending.step.label}: timeout cancellation not observed")
        cancelled = [e for e in self.events if e["cycle"] == self.cycle
                     and e.get("delay_ms") is not None and e["result"] == "cancelled"]
        if cancelled:
            self.fail(f"{cancelled[0]['label']}: delayed completion cancelled early")
        if self.model.idle and not any(e["cycle"] == self.cycle and e.get("idle_in") for e in self.events):
            self.fail(f"missing idle IN request on endpoint 0x{self.model.idle.endpoint:02x}")

    def summary(self):
        data = {"model": self.model.name, "sha256": self.model.digest, "id": self.model.identity,
                "cycles": self.cycle,
                "transfers": self.events, "clear_halt": self.recoveries, "error": self.error}

        if self.model.initial:
            data["machine"] = {"initial": self.model.initial, "final": self.model.final,
                               "current": self.state, "rules": len(self.model.steps)}
        else:
            data["steps_per_cycle"] = len(self.model.steps)
            if self.model.scheduled:
                events = self.events
                delayed = [e for e in events if e.get("delay_ms") is not None]
                timeouts = [e for e in events if e.get("timeout") is True]
                idles = [e for e in events if e.get("idle_in") is True]
                scheduling = {
                    "clock": "monotonic",
                    "max_transfers": self.model.max_transfers,
                    "accepted": len(events),
                    "pending": len(self.pending),
                    "delayed": {key: sum(e["result"] == value for e in delayed) for key, value in
                                (("completed", "ok"), ("cancelled", "cancelled"), ("pending", "pending"))},
                    "timeouts": {"confirmed": sum(e["result"] == "timeout_cancelled" for e in timeouts),
                                 "pending": sum(e["result"] == "pending" for e in timeouts)},
                }
                if self.model.idle:
                    scheduling["idle_in"] = {
                        "endpoint": f"0x{self.model.idle.endpoint:02x}",
                        "length": self.model.idle.length,
                        "max_pending": self.model.idle.max_pending,
                        "observed": len(idles),
                        "completed": 0,
                        "cancelled": sum(e["result"] == "idle_cancelled" for e in idles),
                        "disconnected": sum(e["result"] == "idle_disconnected" for e in idles),
                        "pending": sum(e["result"] == "pending" for e in idles),
                        "peak_pending": self.idle_peak,
                    }
                data["scheduling"] = scheduling
        return data
