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


WPA_TOOLS = sdk.CACHE / "wifi-wpa2-v1"
WPA_PACKAGES = ("wpasupplicant", "libpcsclite1", "libdbus-1-3=1.16.2-2ubuntu4",
                "libsystemd0=259.5-0ubuntu3", "libreadline8t64", "libtinfo6")
WPA_LIBS = ("libdbus-1.so.3", "libsystemd.so.0", "libpcsclite.so.1", "libreadline.so.8", "libtinfo.so.6")
WPA_BINS = ("wpa_supplicant", "wpa_cli")


def collect(source, dest, wpa=False):
    libs = source / "usr/lib/x86_64-linux-gnu"
    files = {"bin/iw": source / "usr/bin/iw", "bin/hostapd": source / "usr/sbin/hostapd",
             "lib64/ld-linux-x86-64.so.2": libs / "ld-linux-x86-64.so.2"}
    if wpa:
        for name in WPA_BINS:
            files["bin/" + name] = source / "usr/sbin" / name
    for name in LIBS + (WPA_LIBS if wpa else ()):
        files["lib/" + name] = libs / name
    if not files["bin/iw"].exists():
        files["bin/iw"] = source / "usr/sbin/iw"
    for target, path in files.items():
        if not path.resolve(strict=True).is_relative_to(source):
            raise RuntimeError("Unexpected link in Wi-Fi packages.")
        (dest / target).parent.mkdir(exist_ok=True, parents=True)
        shutil.copy(path, dest / target)


def setup(offline, wpa=False):
    tools = WPA_TOOLS if wpa else TOOLS
    with (sdk.CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if tools.exists():
            verify_tools(tools, wpa)
            return
        if offline:
            flag = "--wpa2" if wpa else "--wifi"
            raise RuntimeError(f"Missing Wi-Fi tools. Run 'setup {flag}' before offline use.")
        prepare(tools, wpa)


def prepare(tools, wpa):
    packages = PACKAGES + (WPA_PACKAGES if wpa else ())
    with tempfile.TemporaryDirectory(dir=sdk.CACHE) as tmp:
        base = Path(tmp)
        source, dest = base / "packages", base / "tools"
        rows = subprocess.check_output(
            ["apt-get", "--print-uris", "download", *packages], cwd=tmp,
            env=dict(os.environ, LC_ALL="C"), text=True).splitlines()
        if len(rows) != len(packages):
            raise RuntimeError("Incomplete package list for the Wi-Fi guest.")
        print("Preparing verified Wi-Fi guest tools...", flush=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for package in pool.map(lambda row: sdk.fetch(row, base), rows):
                subprocess.run(["dpkg-deb", "-x", package, source], check=True)
        collect(source, dest, wpa)
        (dest / "packages.txt").write_text("\n".join(" ".join(shlex.split(r)[1:]) for r in rows) + "\n")
        verify_tools(dest, wpa)
        dest.rename(tools)


def verify_tools(dest, wpa=False):
    for name in ("iw", "hostapd") + (WPA_BINS if wpa else ()):
        deps = subprocess.check_output(
            [dest / "lib64/ld-linux-x86-64.so.2", "--library-path", dest / "lib",
             "--list", dest / "bin" / name], text=True, env={"LC_ALL": "C"})
        if any(" => " in line and f" => {dest}/" not in line for line in deps.splitlines()):
            raise RuntimeError(f"Incomplete Wi-Fi guest library set for {name}.")


STEPS = ("ISOLATED", "AP", "SCAN", "ASSOCIATED", "DHCP", "PING", "DISCONNECTED")
MARKERS = tuple("KML_WIFI_" + step for step in STEPS)


USB_MARKERS = ("KML_WIFI_OWNED", *MARKERS[2:])


def checkpoints(physical, wpa):
    markers = USB_MARKERS if physical else MARKERS
    if not wpa:
        return markers
    index = markers.index("KML_WIFI_ASSOCIATED")
    return (*markers[:index], "KML_WIFI_WPA2", *markers[index:])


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


def install(root, fault, physical=False, wpa=False):
    tools = WPA_TOOLS if wpa else TOOLS
    bins = ("iw", "hostapd") + (WPA_BINS if wpa else ())
    libs = LIBS + (WPA_LIBS if wpa else ())
    for name in ["lib64/ld-linux-x86-64.so.2", *("bin/" + b for b in bins), *("lib/" + lib for lib in libs)]:
        if physical and name == "bin/hostapd":
            continue
        source = tools / name
        if not source.resolve(strict=True).is_relative_to(tools):
            raise RuntimeError("Unexpected link in Wi-Fi guest tools.")
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, root / name)
    if physical:
        return
    if fault == "no-dhcp":
        (root / "wifi-no-dhcp").touch()
    shutil.copyfile(Path(__file__).with_name("wifi.sh"), root / "wifi.sh")


def evidence(log, fault="", physical=False, throughput=False, minimum=None,
             wpa=False, bidirectional=False, upload_minimum=None):
    markers = checkpoints(physical, wpa)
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
    record["security"] = "wpa2" if wpa else "open"
    if throughput:
        record["minimum_mbps"] = minimum
    if bidirectional:
        record["minimum_upload_mbps"] = upload_minimum
    if throughput and "KML_WIFI_PING" in lines and "KML_WIFI_DISCONNECTED" in lines:
        directions = [("download", "KML_TRANSFER")]
        if bidirectional:
            directions.append(("upload", "KML_UPLOAD"))
        previous = end
        for direction, tag in directions:
            found = [(idx, line) for idx, line in enumerate(lines) if line.startswith(tag)]
            if len(found) != 1:
                break
            index, line = found[0]
            match = re.fullmatch(tag + r" 1048576 ([1-9]\d{0,4})", line)
            if not match or not previous < index < lines.index("KML_WIFI_DISCONNECTED"):
                break
            ticks = int(match[1])
            record[direction] = {"bytes": 1048576, "milliseconds": ticks * 10,
                                 "mbps": round(838.8608 / ticks, 4)}
            previous = index
    return record


def validate(log, fault, physical=False, throughput=False, minimum=None,
             wpa=False, bidirectional=False, upload_minimum=None):
    record = evidence(log, fault, physical, throughput, minimum, wpa, bidirectional, upload_minimum)
    if fault:
        raise RuntimeError("Expected the injected Wi-Fi fault to stop the guest.")
    if not record["checkpoints_match"] or sorted(record["reply_sequences"]) != [0, 1, 2]:
        raise RuntimeError("Incomplete Wi-Fi checkpoints or ICMP replies. See serial.log.")
    if bidirectional and "upload" not in record:
        raise RuntimeError("Missing or invalid Wi-Fi upload measurement.")
    if throughput:
        if "download" not in record:
            raise RuntimeError("Missing or invalid Wi-Fi download measurement.")
        rate = record["download"]["mbps"]
        if minimum is not None and rate < minimum:
            raise RuntimeError(f"Wi-Fi download {rate} Mbit/s below required {minimum} Mbit/s.")

    if bidirectional:
        rate = record["upload"]["mbps"]
        if upload_minimum is not None and rate < upload_minimum:
            raise RuntimeError(f"Wi-Fi upload {rate} Mbit/s below required {upload_minimum} Mbit/s.")
