# SPDX-License-Identifier: GPL-2.0-only
"""Declarative USB 2.0 devices, register access and deterministic transfer scenarios."""
import hashlib
import re
import tomllib
from dataclasses import dataclass, replace

from . import async_usb, ethernet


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

    @property
    def direction(self):
        return "IN" if self.endpoint & 0x80 else "OUT"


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

    @property
    def vendor(self):
        return any(step.control for step in self.steps)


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


def parse_step(item, i, ports, registers, machine):
    kind = "Rule" if machine else "Step"
    where = f"{kind} {i}"
    allowed = {"label", "endpoint", "control", "length", "data", "register", "stall"}
    fields(item, allowed | ({"state", "next"} if machine else set()), where)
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
    return Step(label, ep, data, stall, control, length, register, state, target)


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
    doc = tomllib.loads(raw.decode("utf-8"))
    fields(doc, {"device", "step", "registers", "machine", "rule", "ethernet", "async"}, "model")
    device = doc.get("device", {})
    fields(device, {"name", "id", "endpoints"}, "device")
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
    if not isinstance(sequence, list) or not 1 <= len(sequence) <= 256:
        raise ValueError(f"Supply 1 to 256 [[{kind}]] entries.")
    steps = tuple(parse_step(item, i, ports, values, machine) for i, item in enumerate(sequence, 1))
    if "async" in doc:
        batch = async_usb.parse(doc["async"], steps)
        by_ep = {step.endpoint: step for step in steps}
        if batch.timeout:
            steps += (replace(by_ep[batch.timeout], label="Retry read"),)
        steps += (replace(by_ep[batch.disconnect], label="Read during disconnect", data=b""),)
        return Model(title, identity.lower(), ports, steps, hashlib.sha256(raw).hexdigest(), batch=batch)
    if machine:
        validate_graph(steps, initial, final)
    return Model(title, identity.lower(), ports, steps, hashlib.sha256(raw).hexdigest(),
                 tuple(values.items()), initial, final)


def load(path):
    with path.open("rb") as stream:
        raw = stream.read(1048577)
    if len(raw) > 1048576:
        raise ValueError("A model must fit in 1 MiB.")
    return parse(raw)


class Replay:
    def __init__(self, model):
        self.model = model
        self.cycle = 0
        self.index = 0
        self.events = []
        self.error = ""
        self.halted = {}
        self.recoveries = []
        self.state = model.initial
        self.registers = dict(model.registers)
        self.received = set()
        self.rules = {(s.state, s.endpoint, s.control): s for s in model.steps if s.state}

    def fail(self, detail):
        self.error = f"Cycle {self.cycle}, step {self.index + 1}: {detail}"
        raise RuntimeError(self.error)

    def begin(self):
        if self.cycle:
            self.complete()
        self.halted.clear()
        self.received.clear()
        self.state = self.model.initial
        self.registers = dict(self.model.registers)
        self.cycle += 1
        self.index = 0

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
        if self.index >= 256:
            self.fail(f"unexpected transfer on {request} (256 transfers per session limit)")
        if self.model.initial:
            step = self.rules.get((self.state, ep, control))
            if not step:
                self.fail(f"no rule in state {self.state} for {request}")
            return step
        if self.index == len(self.model.steps):
            self.fail(f"unexpected transfer on {request}")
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

    def transfer(self, ep, length, payload, control=None):
        if ep in self.halted:
            self.fail(f"endpoint 0x{ep:02x} still halted, expected CLEAR_FEATURE")
        step = self.select(ep, control)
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
        if step.stall and not control:
            self.halted[ep] = self.index + 1
        if self.model.batch:
            self.received.add(ep)
        self.index += 1
        self.events.append({"cycle": self.cycle, "step": self.index, "label": step.label,
                            "endpoint": f"0x{ep:02x}", "direction": step.direction,
                            "bytes": 0 if step.stall else len(step.data), "requested": length,
                            "result": "stall" if step.stall else "ok"})
        event = self.events[-1]
        if control:
            event["control"] = {"type": control.type, "request": control.request,
                                "value": control.value, "index": control.index}
        if step.register:
            event["register"] = step.register
        if self.model.initial:
            event.update(state=self.state, next=step.target)
            self.state = step.target
        return step

    def complete(self):
        if self.model.initial:
            if not self.index or self.state != self.model.final:
                self.fail(f"session ended in state {self.state}, expected {self.model.final} after activity")
            return
        if not self.cycle or self.index != len(self.model.steps):
            self.fail(f"missing transfer for {self.model.steps[self.index].label}")

    def summary(self):
        data = {"model": self.model.name, "sha256": self.model.digest, "id": self.model.identity,
                "cycles": self.cycle,
                "transfers": self.events, "clear_halt": self.recoveries, "error": self.error}

        if self.model.initial:
            data["machine"] = {"initial": self.model.initial, "final": self.model.final,
                               "current": self.state, "rules": len(self.model.steps)}
        else:
            data["steps_per_cycle"] = len(self.model.steps)
        return data
