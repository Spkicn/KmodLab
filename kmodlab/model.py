# SPDX-License-Identifier: GPL-2.0-only
"""Declarative USB 2.0 bulk devices and deterministic transfer scenarios."""
import hashlib
import re
import tomllib
from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    label: str
    endpoint: int
    data: bytes
    stall: bool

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


def parse(raw):
    doc = tomllib.loads(raw.decode("utf-8"))
    fields(doc, {"device", "step"}, "model")
    device = doc.get("device", {})
    fields(device, {"name", "id", "endpoints"}, "device")
    title = name(device.get("name"), "device.name")
    identity = device.get("id")
    if not isinstance(identity, str) or not re.fullmatch(r"[a-fA-F0-9]{4}:[a-fA-F0-9]{4}", identity):
        raise ValueError("device.id must use VID:PID notation.")
    ports = device.get("endpoints")
    if not isinstance(ports, list) or not 1 <= len(ports) <= 30:
        raise ValueError("Supply 1 to 30 device.endpoints.")
    ports = tuple(map(endpoint, ports))
    if len(set(ports)) != len(ports):
        raise ValueError("Duplicate bulk endpoint.")
    sequence = doc.get("step")
    if not isinstance(sequence, list) or not 1 <= len(sequence) <= 256:
        raise ValueError("Supply 1 to 256 [[step]] entries.")
    steps = []
    for i, item in enumerate(sequence, 1):
        fields(item, {"label", "endpoint", "data", "stall"}, f"step {i}")
        label = name(item.get("label", f"Step {i}"), f"step {i} label")
        ep = endpoint(item.get("endpoint"))
        if ep not in ports:
            raise ValueError(f"Step {i} uses undeclared endpoint 0x{ep:02x}.")
        stall = item.get("stall", False)
        if type(stall) is not bool:
            raise ValueError(f"Step {i} stall must be true or false.")
        if stall and ep & 128:
            if "data" in item:
                raise ValueError(f"Step {i} cannot provide data for a stalled IN.")
            data = b""
        else:
            try:
                data = bytes.fromhex(item["data"])
            except (KeyError, ValueError, TypeError):
                raise ValueError(f"Step {i} needs a hexadecimal data string.") from None
            if len(data) > 65535:
                raise ValueError(f"Step {i} exceeds 65535 bytes.")
        steps.append(Step(label, ep, data, stall))
    return Model(title, identity.lower(), ports, tuple(steps), hashlib.sha256(raw).hexdigest())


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

    def fail(self, detail):
        self.error = f"Cycle {self.cycle}, step {self.index + 1}: {detail}"
        raise RuntimeError(self.error)

    def begin(self):
        if self.cycle:
            self.complete()
        self.halted.clear()
        self.cycle += 1
        self.index = 0

    def clear_halt(self, ep):
        if ep in self.halted:
            self.recoveries.append({"cycle": self.cycle, "stall_step": self.halted.pop(ep),
                                    "after_step": self.index, "endpoint": f"0x{ep:02x}"})

    def transfer(self, ep, length, payload):
        if ep in self.halted:
            self.fail(f"endpoint 0x{ep:02x} still halted, expected CLEAR_FEATURE")
        if not self.cycle or self.index == len(self.model.steps):
            self.fail(f"unexpected transfer on 0x{ep:02x}")
        step = self.model.steps[self.index]
        if ep != step.endpoint:
            self.fail(f"{step.label}: expected endpoint 0x{step.endpoint:02x}, got 0x{ep:02x}")
        if step.direction == "OUT":
            if payload != step.data or length != len(payload):
                offset = next((i for i, (a, b) in enumerate(zip(step.data, payload)) if a != b),
                              min(len(step.data), len(payload)))
                self.fail(f"{step.label}: OUT mismatch at byte {offset} "
                          f"(expected {len(step.data)} bytes, received {len(payload)})")
        elif payload or length < len(step.data):
            self.fail(f"{step.label}: IN needs {len(step.data)} bytes, driver requested {length}")
        if step.stall:
            self.halted[ep] = self.index + 1
        self.index += 1
        self.events.append({"cycle": self.cycle, "step": self.index, "label": step.label,
                            "endpoint": f"0x{ep:02x}", "direction": step.direction,
                            "bytes": 0 if step.stall else len(step.data), "requested": length,
                            "result": "stall" if step.stall else "ok"})
        return step

    def complete(self):
        if not self.cycle or self.index != len(self.model.steps):
            self.fail(f"missing transfer for {self.model.steps[self.index].label}")

    def summary(self):
        return {"model": self.model.name, "sha256": self.model.digest, "id": self.model.identity,
                "cycles": self.cycle, "steps_per_cycle": len(self.model.steps),
                "transfers": self.events, "clear_halt": self.recoveries, "error": self.error}
