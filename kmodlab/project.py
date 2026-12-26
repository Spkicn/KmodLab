# SPDX-License-Identifier: GPL-2.0-only
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import async_usb, firmware, parameters, station, wifi
from .diagnostics import FAULT
from .releases import check_release
from .station import Profile
from .usb import Options


@dataclass(frozen=True)
class Project:
    source: Path
    name: str
    sysfs: tuple[str, ...] = ()
    interface: str = ""
    alias_prefix: str = ""
    timeout: int = 90
    releases: tuple[str, ...] = ()
    usb: Options = Options()
    break_at: str = ""
    wait_gdb: bool = False
    usb_trace: bool = False
    kmemleak: bool = False
    firmware: tuple[tuple[str, str], ...] = ()
    firmware_dir: Path | None = None
    usb_ready: str = ""
    wifi_lab: bool = False
    wifi_fault: str = ""
    station: Profile | None = None
    throughput: bool = False
    min_mbps: float | None = None
    prepare_only: bool = False
    wpa2: bool = False
    bidirectional: bool = False
    min_upload_mbps: float | None = None
    params: tuple[tuple[str, str], ...] = ()

    @property
    def module(self):
        return self.name.replace("-", "_")


def parse(path):
    with path.open("rb") as f:
        doc = tomllib.load(f)
    mod = doc.get("module", {})
    test = doc.get("test", {})
    kernel = doc.get("kernel", {})
    if not all(isinstance(table, dict) for table in (mod, test, kernel)):
        raise ValueError("[module], [test] and [kernel] must be TOML tables.")
    unknown = ((doc.keys() - {"module", "test", "kernel", "firmware", "parameters"}) | (mod.keys() - {"name", "source"})
               | (kernel.keys() - {"releases"})
               | (test.keys() - {"interface", "sysfs", "timeout", "alias_prefix", "usb_ready"}))
    if unknown:
        raise ValueError(f"Unknown configuration keys: {', '.join(sorted(unknown))}")
    name = mod.get("name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", name):
        raise ValueError("Set module.name to the module filename without the .ko extension.")
    src = mod.get("source", ".")
    if not isinstance(src, str) or not src:
        raise ValueError("module.source must be a nonempty directory path.")
    source = config_path(src, path.parent)
    if not any((source / f).is_file() for f in ("Kbuild", "Makefile")):
        raise ValueError(f"No Kbuild or Makefile found in {source}")
    checks = test.get("sysfs", [])
    if not isinstance(checks, list) or not all(
        isinstance(s, str) and re.fullmatch(r"/sys/[\w:./+-]+", s) and ".." not in Path(s).parts
        for s in checks
    ):
        raise ValueError("test.sysfs must be a list of paths under /sys/.")
    iface = test.get("interface", "")
    if not isinstance(iface, str) or not re.fullmatch(r"[\w.-]{0,15}", iface, re.ASCII):
        raise ValueError("test.interface accepts up to 15 ASCII letters, digits, dots, underscores or hyphens.")
    alias = test.get("alias_prefix", "")
    if not isinstance(alias, str):
        raise ValueError("test.alias_prefix must be a string.")
    timeout = test.get("timeout", 90)
    if type(timeout) is not int or not 1 <= timeout <= 600:
        raise ValueError("test.timeout must be an integer between 1 and 600 seconds.")
    releases = kernel.get("releases", [])
    if not isinstance(releases, list) or ("releases" in kernel and not releases):
        raise ValueError("kernel.releases must be a nonempty list of Ubuntu kernel releases.")
    ready = test.get("usb_ready", "")
    if not isinstance(ready, str) or (ready and (
            not re.fullmatch(r"/(?:dev|sys)/[\w:.+-]+(?:/[\w:.+-]+)*", ready, re.ASCII)
            or any(part in (".", "..") for part in ready.split("/")))):
        raise ValueError("test.usb_ready must be a guest path under /dev/ or /sys/.")
    files = firmware.manifest(doc["firmware"]) if "firmware" in doc else ()
    return Project(source, name, tuple(checks), iface, alias, timeout,
                   tuple(check_release(k) for k in releases), firmware=files, usb_ready=ready,
                   params=parameters.settings(doc.get("parameters", {})))


def config_path(value, base=Path("."), *, resolve=True):
    if re.match(r"^[A-Za-z]:[\\/]", value):
        value = subprocess.check_output(["wslpath", "-u", value], text=True).strip()
    path = base / value.replace("\\", "/")
    return path.resolve() if resolve else path.absolute()


def load_order(target, dependencies):
    """Load dependencies before their dependents. modinfo omits built-in modules."""
    done, visiting, ordered = set(), set(), []

    def visit(name):
        name = name.replace("-", "_")
        if name in done:
            return
        if name in visiting:
            raise ValueError(f"Circular dependency involving module {name}")
        visiting.add(name)
        for child in dependencies(name):
            visit(child)
        visiting.remove(name)
        done.add(name)
        ordered.append(name)

    visit(target)
    return ordered


def validate_device(project, opts):
    station.check(project, opts)
    if project.firmware_dir is not None and not project.firmware:
        raise ValueError("--firmware-dir needs a [firmware] table with pinned SHA-256 digests.")
    if opts.identity and not opts.virtual and project.firmware and project.firmware_dir is None:
        raise ValueError("Physical USB tests with [firmware] require --firmware-dir DIR.")
    if opts.identity and project.usb_ready and not opts.require_bound:
        raise ValueError("test.usb_ready requires --require-bound for USB tests.")
    if opts.asynchronous and project.interface:
        raise ValueError("Async teardown tests cannot run network interface checks.")
    if opts.model and opts.model.network:
        if not project.interface or project.interface in (".", "..", "lo"):
            raise ValueError("An Ethernet model requires test.interface for the USB network device.")
        if project.module == "kmlcheck":
            raise ValueError("Module name kmlcheck is reserved for Ethernet tests.")


def validate_log(log, version, project, modules):
    markers = [f"KML_KERNEL {version}"]
    if project.firmware_dir is not None:
        markers.extend(f"KML_FIRMWARE_OK {name}" for name, _ in project.firmware)
    if project.kmemleak:
        markers.append("KML_KMEMLEAK_READY")
    checks = [f"KML_PARAM_OK {name}={value}" for name, value in project.params]
    for module in modules:
        if module == project.module:
            markers.extend(checks)
        markers.append(f"KML_LOADED {module}")
    net = project.usb.model and project.usb.model.network
    for marker in project.usb.markers():
        if project.usb.asynchronous and marker == "KML_USB_REMOVE":
            markers.extend(f"KML_EXISTS {p}" for p in project.sysfs)
        if net and marker == "KML_USB_ABSENT":
            markers.append(f"KML_NET_REMOVED {project.interface}")
        if marker.startswith("KML_ASYNC_NEXT "):
            markers.extend(checks)
        markers.append(marker)
        if project.usb_ready and marker == "KML_USB_BOUND":
            markers.append(f"KML_USB_READY_PATH {project.usb_ready}")
        if net and marker == "KML_USB_BOUND":
            markers.extend(net.markers(project.interface))
    if not project.usb.asynchronous:
        markers.extend(f"KML_EXISTS {p}" for p in project.sysfs)
    if project.interface and not net:
        markers.append("KML_LINK_CYCLE " + project.interface)
    if project.wifi_lab or project.station:
        markers.extend(wifi.checkpoints(bool(project.station), project.wpa2))
    if project.kmemleak:
        markers.append("KML_KMEMLEAK_CLEAN")
    markers.append("KML_CHECKS_DONE")
    fault = FAULT.search(log)
    if fault:
        raise RuntimeError(f"Guest failure: {fault[0]}")
    if project.wifi_lab or project.station:
        wifi.validate(log, project.wifi_fault, bool(project.station), project.throughput, project.min_mbps,
                      project.wpa2, project.bidirectional, project.min_upload_mbps)
    if project.usb.asynchronous:
        async_usb.validate(project.usb.model.batch, project.usb.sessions, log)
    if net:
        expected = net.markers(project.interface)[1]
        observed = [line for line in log.splitlines() if line.startswith("KML_NET_STATS ")]
        if observed != [expected] * (1 + int(project.usb.replug)):
            raise RuntimeError(f"Ethernet counter mismatch. Expected {expected} per session, got {observed}.")
    lines = iter(log.splitlines())
    for marker in markers:
        if marker not in lines:
            raise RuntimeError(f"Missing or out-of-order guest marker: {marker}")
