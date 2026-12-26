# SPDX-License-Identifier: GPL-2.0-only
"""Hold a batch of bulk transfers, correlate cancellations and audit cleanup."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    width: int
    disconnect: int
    timeout: int

    def expected(self):
        retries = int(bool(self.timeout))
        count = self.width + 1 + retries
        return self.width, self.width, count, count, 1 + retries, retries


def parse(table, steps):
    if not isinstance(table, dict) or table.keys() - {"timeout_endpoint", "disconnect_endpoint"}:
        raise ValueError("Invalid [async] table or unknown fields.")
    endpoints = {s.endpoint for s in steps}
    if not 2 <= len(steps) <= 16 or len(endpoints) != len(steps):
        raise ValueError("Use 2 to 16 async steps with distinct endpoints.")
    if any(s.control or s.stall or s.register for s in steps):
        raise ValueError("Async batches support fixed bulk data only.")

    def inbound(key):
        ep = table.get(key)
        if type(ep) is not int or ep not in endpoints or not ep & 128:
            raise ValueError(f"async.{key} must select an IN endpoint in the batch.")
        return ep

    return Plan(len(steps), inbound("disconnect_endpoint"),
                inbound("timeout_endpoint") if "timeout_endpoint" in table else 0)


class Batch:
    """Key outstanding packets by usbredir ID. No response bytes enter reports."""
    def __init__(self, replay):
        self.replay = replay
        self.plan = replay.model.batch
        self.pending = {}
        self.sessions = []
        self.phase = "idle"

    def start(self):
        if self.pending or self.phase not in ("idle", "removed"):
            self.replay.fail("previous async session not drained")
        self.phase = "collect"
        self.session = {"cycle": self.replay.cycle, "peak_pending": 0,
                        "replies": 0, "cancelled": 0, "disconnected": 0}
        self.sessions.append(self.session)

    def answer(self, ident):
        event, response = self.pending.pop(ident)
        self.session["replies"] += 1
        event.update(result="ok", reply_order=self.session["replies"], bytes=event.pop("planned"))
        return ident, response

    def accept(self, ident, response):
        event = self.replay.events[-1]
        if ident in self.pending:
            self.replay.fail("duplicate pending usbredir ID")
        self.pending[ident] = (event, response)
        event.update(result="pending", planned=event["bytes"], bytes=0)
        self.session["peak_pending"] = max(len(self.pending), self.session["peak_pending"])
        if self.phase == "collect":
            if len(self.pending) < self.plan.width:
                return []
            self.phase = "timeout" if self.plan.timeout else "arm"
            order = [key for key, (row, _) in self.pending.items()
                     if int(row["endpoint"], 16) != self.plan.timeout]
            return [self.answer(key) for key in reversed(order)]
        if self.phase == "retry":
            self.phase = "arm"
            return [self.answer(ident)]
        if self.phase == "arm":
            self.phase = "armed"
            return []
        self.replay.fail(f"unexpected async submission during {self.phase}")

    def cancel(self, ident):
        if self.phase == "removed":
            return
        if self.phase != "timeout" or ident not in self.pending:
            self.replay.fail("unexpected async cancellation")
        event, _ = self.pending.pop(ident)
        event.pop("planned")
        event.update(result="cancelled", bytes=0)
        self.session["cancelled"] += 1
        self.phase = "retry"

    def remove(self):
        if self.phase != "armed" or len(self.pending) != 1:
            self.replay.fail("disconnect requires one outstanding read")
        _, (event, _) = self.pending.popitem()
        event.pop("planned")
        event.update(result="disconnected", bytes=0)
        self.session["disconnected"] = 1
        self.phase = "removed"

    def summary(self):
        return {"width": self.plan.width, "phase": self.phase, "pending": len(self.pending),
                "sessions": self.sessions}


FIELDS = ("allocated", "released", "submitted", "callbacks", "cancelled", "retries")
AUDIT = re.compile(r"KML_ASYNC_AUDIT ([0-9]{1,2})" + r" ([0-9]{1,10})" * len(FIELDS))


def observations(serial):
    rows = {}
    for line in serial.splitlines():
        if line.startswith("KML_ASYNC_AUDIT "):
            match = AUDIT.fullmatch(line)
            if match:
                cycle, *values = map(int, match.groups())
                rows[cycle] = dict(zip(FIELDS, values))
    return rows


def validate(plan, count, serial):
    rows = observations(serial)
    lines = [s for s in serial.splitlines() if s.startswith("KML_ASYNC_AUDIT")]
    if len(lines) != count or set(rows) != set(range(1, count + 1)):
        raise RuntimeError("Missing, duplicate or malformed async audit.")
    for cycle, row in rows.items():
        for key, expected in zip(FIELDS, plan.expected()):
            if row[key] != expected:
                raise RuntimeError(f"Async cycle {cycle}: {key} expected {expected}, got {row[key]}.")


def evidence(plan, count, serial, transport):
    rows = observations(serial)
    expected = dict(zip(FIELDS, plan.expected()))
    markers = set(serial.splitlines())
    sessions = []
    for host in transport["sessions"]:
        cycle = host["cycle"]
        guest = rows.get(cycle)
        sessions.append({**host, "driver": guest, "counts_match": guest == expected,
                         "unloaded": f"KML_UNLOADED {cycle}" in markers})
    return {"requested": count, "expected": expected, "sessions": sessions,
            "pending": transport["pending"], "phase": transport["phase"],
            "unloaded": sum(r["unloaded"] for r in sessions),
            "peak_pending": max((r["peak_pending"] for r in sessions), default=0),
            "scope": "Driver-reported URB counts and observed model requests only."}
