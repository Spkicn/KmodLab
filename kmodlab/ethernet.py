# SPDX-License-Identifier: GPL-2.0-only
"""Deterministic Ethernet exchanges for the private USB model and guest checker."""
import re
from dataclasses import dataclass

PEER = bytes.fromhex("02 00 00 00 00 02")
TYPE = bytes.fromhex("88 b5")
COUNTERS = ("tx_packets", "rx_packets", "tx_bytes", "rx_bytes", "rx_dropped", "rx_errors",
            "tx_dropped", "tx_errors")


@dataclass(frozen=True)
class Ethernet:
    mac: str
    mtu: int
    size: int
    plan: str
    tx: int
    rx: int

    def exchanges(self):
        local = bytes.fromhex(self.mac.replace(":", ""))
        for seq, action in enumerate(self.plan, 1):
            data = bytes((seq + i) % 256 for i in range(self.size - 14))
            yield f"Transmit {seq}", self.tx, PEER + local + TYPE + data
            reply = local + PEER + TYPE + data
            if action == "D":
                reply = b""
            elif action == "R":
                reply = reply[:10]
            elif action == "C":
                reply = reply[:-1] + bytes([reply[-1] ^ 1])
            label = {"E": "Echo", "D": "Drop", "R": "Runt", "C": "Corrupt"}[action]
            yield f"{label} {seq}", self.rx, reply

    def expected(self):
        tx = len(self.plan)
        errors = self.plan.count("R")
        dropped = errors + self.plan.count("D")
        rx = tx - dropped
        return (tx, rx, tx * self.size, rx * self.size, dropped, errors, 0, 0)

    def markers(self, iface):
        counts = " ".join(map(str, self.expected()))
        return [f"KML_NET_UP {iface} {self.mac} {self.mtu}",
                f"KML_NET_STATS {counts}", f"KML_LINK_CYCLE {iface}"]


def evidence(net, iface, serial):
    expected = dict(zip(COUNTERS, net.expected()))
    sessions = []
    up = net.markers(iface)[0]
    for line in serial.splitlines():
        if line == up:
            sessions.append({"cycle": len(sessions) + 1, "link_down": False, "removed": False})
        elif sessions:
            if re.fullmatch(r"KML_NET_STATS(?: [0-9]{1,20}){8}", line):
                actual = dict(zip(COUNTERS, map(int, line.split()[1:])))
                sessions[-1].update(counters=actual, counters_match=actual == expected)
            elif line == f"KML_LINK_CYCLE {iface}":
                sessions[-1]["link_down"] = True
            elif line == f"KML_NET_REMOVED {iface}":
                sessions[-1]["removed"] = True
    faults = {"drop": "D", "runt": "R", "corrupt": "C"}
    return {"interface": iface, "mac": net.mac, "mtu": net.mtu, "frame_size": net.size,
            "expected": expected, "sessions": sessions,
            "faults": {name: [i for i, action in enumerate(net.plan, 1) if action == code]
                       for name, code in faults.items()}}


def parse(table, ports):
    allowed = {"mac", "mtu", "frames", "frame_size", "drop", "runt", "corrupt"}
    if not isinstance(table, dict) or table.keys() - allowed:
        raise ValueError("Invalid [ethernet] table or unknown fields.")
    if len(ports) != 2 or sum(ep < 128 for ep in ports) != 1:
        raise ValueError("Ethernet needs exactly one OUT and one IN endpoint.")
    mac = table.get("mac")
    if not isinstance(mac, str) or not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", mac):
        raise ValueError("Set ethernet.mac to a six-byte colon-separated address.")
    local = bytes.fromhex(mac.replace(":", ""))
    if local[0] & 1 or local in (bytes(6), PEER):
        raise ValueError("Use a nonzero unicast MAC distinct from the peer.")

    def number(field, low, high):
        value = table.get(field)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"ethernet.{field} must be an integer in {low}..{high}.")
        return value

    mtu = number("mtu", 68, 1500)
    size = number("frame_size", 60, mtu + 14)
    count = number("frames", 1, 64)
    plan = ["E"] * count
    for field, code in (("drop", "D"), ("runt", "R"), ("corrupt", "C")):
        items = table.get(field, [])
        if not isinstance(items, list):
            raise ValueError(f"ethernet.{field} must be a list.")
        for seq in items:
            if type(seq) is not int or not 1 <= seq <= count or plan[seq - 1] != "E":
                raise ValueError(f"Use unique, non-overlapping frame numbers in 1..{count}.")
            plan[seq - 1] = code
    return Ethernet(mac.lower(), mtu, size, "".join(plan), *sorted(ports))
