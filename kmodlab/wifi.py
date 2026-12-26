# SPDX-License-Identifier: GPL-2.0-only
"""Isolated access point and station using the guest's mac80211_hwsim module."""
import fcntl
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import sdk

# Match the Ubuntu 26.04 base runtime even when transient updates leave the mirror.
PACKAGES = ("iw", "hostapd", "libnl-3-200", "libnl-genl-3-200", "libnl-route-3-200",
            "zlib1g", "libzstd1", "libssl3t64=3.5.5-1ubuntu3", "libc6=2.43-2ubuntu2")
TOOLS = sdk.CACHE / "wifi-hwsim-v1"
MODULE = "mac80211_hwsim"
LIBS = ("libc.so.6", "libm.so.6", "libnl-3.so.200", "libnl-genl-3.so.200",
        "libnl-route-3.so.200", "libssl.so.3", "libcrypto.so.3", "libz.so.1", "libzstd.so.1")


def collect(source, dest):
    libs = source / "usr/lib/x86_64-linux-gnu"
    files = {"bin/iw": source / "usr/bin/iw", "bin/hostapd": source / "usr/sbin/hostapd",
             "lib64/ld-linux-x86-64.so.2": libs / "ld-linux-x86-64.so.2"}
    for name in LIBS:
        files["lib/" + name] = libs / name
    if not files["bin/iw"].exists():
        files["bin/iw"] = source / "usr/sbin/iw"
    for target, path in files.items():
        if not path.resolve(strict=True).is_relative_to(source):
            raise RuntimeError("Unexpected link in Wi-Fi packages.")
        (dest / target).parent.mkdir(exist_ok=True, parents=True)
        shutil.copy(path, dest / target)


def setup(offline):
    with (sdk.CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if TOOLS.exists():
            verify_tools(TOOLS)
            return
        if offline:
            raise RuntimeError("Missing Wi-Fi tools. Run 'setup --wifi' before offline use.")
        prepare()


def prepare():
    with tempfile.TemporaryDirectory(dir=sdk.CACHE) as tmp:
        base = Path(tmp)
        source, dest = base / "packages", base / "tools"
        rows = subprocess.check_output(
            ["apt-get", "--print-uris", "download", *PACKAGES], cwd=tmp,
            env=dict(os.environ, LC_ALL="C"), text=True).splitlines()
        if len(rows) != len(PACKAGES):
            raise RuntimeError("Incomplete package list for the Wi-Fi guest.")
        print("Preparing verified Wi-Fi guest tools...", flush=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for package in pool.map(lambda row: sdk.fetch(row, base), rows):
                subprocess.run(["dpkg-deb", "-x", package, source], check=True)
        collect(source, dest)
        (dest / "packages.txt").write_text("\n".join(" ".join(shlex.split(r)[1:]) for r in rows) + "\n")
        verify_tools(dest)
        dest.rename(TOOLS)


def verify_tools(dest):
    for name in ("iw", "hostapd"):
        deps = subprocess.check_output(
            [dest / "lib64/ld-linux-x86-64.so.2", "--library-path", dest / "lib",
             "--list", dest / "bin" / name], text=True, env={"LC_ALL": "C"})
        if any(" => " in line and f" => {dest}/" not in line for line in deps.splitlines()):
            raise RuntimeError(f"Incomplete Wi-Fi guest library set for {name}.")


STEPS = ("ISOLATED", "AP", "SCAN", "ASSOCIATED", "DHCP", "PING", "DISCONNECTED")
MARKERS = tuple("KML_WIFI_" + step for step in STEPS)


USB_MARKERS = ("KML_WIFI_OWNED", *MARKERS[2:])


def check_kernel(version, physical=False):
    root = sdk.target_root(version)
    config = root / "boot" / f"config-{version}"
    options = set(config.read_text().splitlines()) if config.is_file() else set()
    required = ("CONFIG_INET=y", "CONFIG_PACKET=y")
    if physical:
        if not options.intersection({"CONFIG_CFG80211=m", "CONFIG_CFG80211=y"}):
            raise RuntimeError(f"Physical Wi-Fi needs CONFIG_CFG80211 on {version}.")
    else:
        required = ("CONFIG_MAC80211_HWSIM=m", "CONFIG_NET_NS=y", *required)
    for option in required:
        if option not in options:
            raise RuntimeError(f"Wi-Fi lab needs {option} on {version}. Try an Ubuntu generic guest.")


def install(root, fault, physical=False):
    for name in ["bin/iw", "bin/hostapd", "lib64/ld-linux-x86-64.so.2", *("lib/" + lib for lib in LIBS)]:
        if physical and name == "bin/hostapd":
            continue
        source = TOOLS / name
        if not source.resolve(strict=True).is_relative_to(TOOLS):
            raise RuntimeError("Unexpected link in Wi-Fi guest tools.")
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, root / name)
    if physical:
        return
    if fault == "no-dhcp":
        (root / "wifi-no-dhcp").touch()
    shutil.copyfile(Path(__file__).with_name("wifi.sh"), root / "wifi.sh")


def evidence(log, fault="", physical=False, throughput=False, minimum=None):
    markers = USB_MARKERS if physical else MARKERS
    lines = log.splitlines()
    observed = [line for line in lines if line.startswith("KML_WIFI_")]
    completed = []
    for actual, expected in zip(observed, markers):
        if actual != expected:
            break
        completed.append(expected.removeprefix("KML_WIFI_"))
    # Count replies only inside the station's data test.
    start = lines.index("KML_WIFI_DHCP") + 1 if "KML_WIFI_DHCP" in lines else len(lines)
    end = lines.index("KML_WIFI_PING") if "KML_WIFI_PING" in lines else len(lines)
    replies = [int(m[1]) for line in lines[start:end] if (m := re.fullmatch(
        r"1480 bytes from 192\.0\.2\.1: seq=(\d+) ttl=64 time[=<]\d+(?:\.\d+)? ms", line))]
    if physical:
        replies = [int(m[1]) for line in lines[start:end] if (m := re.fullmatch(r"KML_ECHO ([012])", line))]
    record = {"backend": "usb" if physical else MODULE, "fault": fault, "completed": completed,
              "checkpoints_match": observed == list(markers), "reply_sequences": replies,
              "payload_bytes": 1472, "station": "USB station" if physical else "wlan1",
              "access_point": "Pinned test AP" if physical else "wlan0"}
    if throughput:
        record["minimum_mbps"] = minimum
        transfers = [line for line in lines if line.startswith("KML_TRANSFER")]
        if len(transfers) == 1 and "KML_WIFI_PING" in lines and "KML_WIFI_DISCONNECTED" in lines:
            match = re.fullmatch(r"KML_TRANSFER 1048576 ([1-9]\d{0,4})", transfers[0])
            if match and end < lines.index(transfers[0]) < lines.index("KML_WIFI_DISCONNECTED"):
                ticks = int(match[1])
                record["download"] = {"bytes": 1048576, "milliseconds": ticks * 10,
                                      "mbps": round(838.8608 / ticks, 4)}
    return record


def validate(log, fault, physical=False, throughput=False, minimum=None):
    record = evidence(log, fault, physical, throughput, minimum)
    if fault:
        raise RuntimeError("Expected the injected Wi-Fi fault to stop the guest.")
    if not record["checkpoints_match"] or sorted(record["reply_sequences"]) != [0, 1, 2]:
        raise RuntimeError("Incomplete Wi-Fi checkpoints or ICMP replies. See serial.log.")
    if throughput:
        if "download" not in record:
            raise RuntimeError("Missing or invalid Wi-Fi download measurement.")
        rate = record["download"]["mbps"]
        if minimum is not None and rate < minimum:
            raise RuntimeError(f"Wi-Fi download {rate} Mbit/s below required {minimum} Mbit/s.")
