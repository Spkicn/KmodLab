# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in station checks on a single open, isolated test network."""
import hashlib
import ipaddress
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Profile:
    ssid: str
    bssid: str
    frequency: int
    peer: str


def profile(path):
    try:
        with path.open("rb") as stream:
            doc = tomllib.load(stream)
    except (OSError, ValueError):
        raise ValueError("Cannot read Wi-Fi profile. Check the local file and TOML syntax.") from None
    if doc.keys() != {"ssid", "bssid", "frequency", "peer", "security"} or doc["security"] != "open":
        raise ValueError("Specify only ssid, bssid, frequency, peer and security = 'open'.")
    ssid, bssid, freq, peer = (doc[k] for k in ("ssid", "bssid", "frequency", "peer"))
    if not isinstance(ssid, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,31}", ssid) or ssid.endswith(" "):
        raise ValueError("Use a 1-32 character ASCII test SSID without leading or trailing spaces.")
    if (not isinstance(bssid, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", bssid)
            or int(bssid[:2], 16) & 1 or bssid == "00:00:00:00:00:00"):
        raise ValueError("Use the exact unicast BSSID of your test AP.")
    if type(freq) is not int or freq not in (*range(2412, 2473, 5), *range(5180, 5241, 20),
                                             *range(5745, 5826, 20)):
        raise ValueError("Select a supported 2.4 or 5 GHz test frequency in MHz.")
    if not isinstance(peer, str):
        raise ValueError("Use a private IPv4 test peer.")
    try:
        address = ipaddress.IPv4Address(peer)
    except ValueError:
        raise ValueError("Use a private IPv4 test peer.") from None
    ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    if (not any(address in ipaddress.ip_network(net) for net in ranges)
            or address.packed[-1] in (0, 255)):
        raise ValueError("Select a host on an RFC 1918 test subnet with a /24 DHCP lease.")
    return Profile(ssid, bssid.lower(), freq, peer)


def check(project, opts):
    if project.station:
        if not opts.identity or opts.virtual or not opts.require_bound:
            raise ValueError("--wifi-profile requires a physical --usb target and --require-bound.")
        if opts.replug or project.interface:
            raise ValueError("Use a single Wi-Fi session without --replug or test.interface.")
    if project.wifi_fault == "short-download" and not project.throughput:
        raise ValueError("Use --throughput with --fault short-download.")
    if project.throughput and not (project.station or project.wifi_lab):
        raise ValueError("--throughput needs wifi or test --wifi-profile.")
    if project.min_mbps is not None and (not project.throughput or not 0 < project.min_mbps <= 100000):
        raise ValueError("Use --throughput with a positive --min-mbps up to 100000.")


def install(root, project):
    shutil.copyfile(Path(__file__).with_name("station.sh"), root / "station.sh")
    if cfg := project.station:
        (root / "station-profile").write_text(
            f"{cfg.ssid}\n{cfg.bssid}\n{cfg.frequency}\n{cfg.peer}\n", encoding="ascii")
    if project.throughput:
        payload = bytes(range(256)) * 4096
        if project.wifi_lab:
            (root / "fixture").write_bytes(payload[:-1] if project.wifi_fault == "short-download" else payload)
        digest = hashlib.sha256(payload).hexdigest()
        (root / "throughput").write_text(digest + "\n")
