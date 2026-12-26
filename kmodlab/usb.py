# SPDX-License-Identifier: GPL-2.0-only
"""Explicit, single-device USB selection and scoped Windows attachment."""
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import sdk
from .model import Model

SYSFS = Path("/sys/bus/usb/devices")
TABLET = "0627:0001"


@dataclass(frozen=True)
class Options:
    identity: str = ""
    busid: str = ""
    tablet: bool = False
    replug: bool = False
    require_bound: bool = False
    live: bool = False
    model: Model | None = None
    cycles: int | None = None

    @property
    def asynchronous(self):
        return bool(self.model and self.model.batch)

    @property
    def sessions(self):
        return self.cycles or (1 + int(self.replug))

    @property
    def virtual(self):
        return self.tablet or self.model is not None

    def __post_init__(self):
        if self.cycles is not None and (not self.asynchronous or self.replug or
                                        type(self.cycles) is not int or not 1 <= self.cycles <= 32):
            raise ValueError("--cycles requires an async model and a count in 1..32 without --replug.")
        if self.model:
            if self.identity or self.tablet or self.busid:
                raise ValueError("A USB model cannot be combined with another device.")
            object.__setattr__(self, "identity", self.model.identity)
            object.__setattr__(self, "require_bound", True)
        elif self.tablet:
            if self.identity or self.busid:
                raise ValueError("Choose a virtual tablet or one physical USB device.")
            object.__setattr__(self, "identity", TABLET)
        elif self.identity:
            if not re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{4}", self.identity):
                raise ValueError("Use an exact USB identifier in VID:PID format.")
            object.__setattr__(self, "identity", self.identity.lower())
        elif self.busid or self.replug or self.require_bound:
            raise ValueError("Specify --usb VID:PID, --usb-tablet or --model FILE for USB checks.")
        if self.busid and not re.fullmatch(r"[0-9]+-[0-9]+", self.busid):
            raise ValueError("Use a Windows bus ID such as 1-9.")

    def markers(self):
        if not self.identity:
            return []
        present = [f"KML_USB_PRESENT {self.identity}"]
        if self.require_bound:
            present.append("KML_USB_BOUND")
        if self.asynchronous:
            rows = ["KML_USB_READY"]
            audit = " ".join(map(str, self.model.batch.expected()))
            for cycle in range(1, self.sessions + 1):
                if cycle > 1:
                    rows.append(f"KML_ASYNC_NEXT {cycle}")
                rows.extend(present + ["KML_USB_REMOVE", "KML_USB_ABSENT",
                                       f"KML_ASYNC_AUDIT {cycle} {audit}", f"KML_UNLOADED {cycle}"])
            return rows
        if self.replug:
            return ["KML_USB_READY"] + present + ["KML_USB_REMOVE", "KML_USB_ABSENT"] + present
        return ["KML_USB_READY"] + present


@dataclass(frozen=True)
class Device:
    identity: str
    bus: int
    address: int
    port: str
    product: str

    @property
    def node(self):
        return Path(f"/dev/bus/usb/{self.bus:03d}/{self.address:03d}")


def devices(root=SYSFS):
    found = []
    for path in sorted(root.glob("*-*")):
        if ":" in path.name:
            continue
        try:
            def read(attr):
                return (path / attr).read_text().strip()

            if read("bDeviceClass") == "09":
                continue
            identity = f"{read('idVendor')}:{read('idProduct')}".lower()
            product = read("product") if (path / "product").exists() else ""
            found.append(Device(identity, int(read("busnum")), int(read("devnum")), path.name, product))
        except FileNotFoundError:
            continue  # USB device disappeared during enumeration.
    return found


def select(identity, candidates):
    matches = [dev for dev in candidates if dev.identity == identity]
    if len(matches) > 1:
        raise RuntimeError(f"Multiple Linux USB devices match {identity}. Leave only one attached.")
    return matches[0] if matches else None


def usbipd():
    exe = shutil.which("usbipd.exe")
    standard = Path("/mnt/c/Program Files/usbipd-win/usbipd.exe")
    return exe or (str(standard) if standard.is_file() else None)


def windows_devices(exe, *, internal=False):
    result = subprocess.check_output([exe, "state"], timeout=15)
    for device in json.loads(result.decode("utf-8-sig"))["Devices"]:
        match = re.search(r"VID_([0-9a-f]{4})&PID_([0-9a-f]{4})", device.get("InstanceId") or "", re.I)
        if device["BusId"] and match:
            yield {
                "busid": device["BusId"], "identity": ":".join(match.groups()).lower(),
                "product": device["Description"], "shared": bool(device["PersistedGuid"]),
                "attached": bool(device["ClientIPAddress"]), "forced": device["IsForced"],
                **({"share": device["PersistedGuid"]} if internal else {}),
            }


def inventory(as_json):
    exe = usbipd()
    windows = list(windows_devices(exe)) if exe else []
    linux = [{"port": d.port, "identity": d.identity, "product": d.product,
              "node": str(d.node), "writable": os.access(d.node, os.R_OK | os.W_OK)}
             for d in devices()]
    if as_json:
        print(json.dumps({"usbipd": bool(exe), "windows": windows, "linux": linux}, indent=2))
        return
    if exe:
        print("WINDOWS    VID:PID    STATE       PRODUCT")
        for row in windows:
            state = "attached" if row["attached"] else "shared" if row["shared"] else "local"
            print(f"{row['busid']:10} {row['identity']}  {state:11} {row['product']}")
    else:
        print("Windows inventory requires usbipd-win and WSL interop.")
    print("LINUX      VID:PID    DEVICE NODE            PRODUCT")
    for row in linux:
        print(f"{row['port']:10} {row['identity']}  {row['node']:22} {row['product']}")
    if not linux:
        print("No non-hub devices visible in Linux.")


def check_windows(opts, rows):
    row = next((r for r in rows if r["busid"] == opts.busid), None)
    if not row or row["identity"] != opts.identity:
        raise RuntimeError(f"Windows bus {opts.busid} does not match {opts.identity}. Run 'usb'.")
    if row["attached"]:
        raise RuntimeError("Device is already attached. Use --usb without --windows-bus for an existing WSL device.")
    if not row["shared"]:
        raise RuntimeError(f"Device is not shared on bus {opts.busid}. Review docs/usb.md before sharing.")
    return row["share"]


def windows_network_active(identity):
    """Return a boolean only. Avoid collecting interface names, IPs or serial numbers."""
    # Conservatively cover composite functions and all adapters with the same VID:PID.
    vendor, product = identity.split(":")
    pattern = rf"USB\VID_{vendor}&PID_{product}*"
    # The pattern comes from a validated Options.identity, never a device description.
    command = ("$ErrorActionPreference='Stop'; "
               f"$nic=Get-NetAdapter -IncludeHidden | Where-Object {{ $_.PnPDeviceID -like '{pattern}' "
               "-and $_.InterfaceOperationalStatus -eq 1 }; "
               "if ($nic) { 'up' } else { 'idle' }")
    try:
        result = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            stderr=subprocess.DEVNULL, timeout=20).strip()
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("Cannot check Windows network use. Check WSL interop and Get-NetAdapter.") from None
    if result not in (b"up", b"idle"):
        raise RuntimeError("Cannot determine Windows network use.")
    return result == b"up"


def linux_network_active(device, net=Path("/sys/class/net"), root=SYSFS):
    parent = (root / device.port).resolve(strict=True)
    for iface in net.iterdir():
        if (iface / "device").resolve().is_relative_to(parent):
            if int((iface / "flags").read_text(), 0) & 1:
                return True
    return False


def require_idle(device):
    if linux_network_active(device):
        raise RuntimeError("A network interface on this Linux USB device is up.")


def filter_warnings(exe):
    # usbipd prints host-wide filter warnings on stderr. Discard all device rows.
    try:
        result = subprocess.run([exe, "list"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=15, check=True)
    except (OSError, subprocess.SubprocessError):
        return ["Could not inspect host USB filters. Review usbipd list."]
    names = re.findall(r"USB filter '([A-Za-z0-9_.-]+)'", result.stderr.decode(errors="replace"))
    return [f"Host USB filter {name} may interfere with sharing." for name in dict.fromkeys(names)]


def preflight(opts, as_json=False):
    """Inspect one physical target without changing ownership or starting a guest."""
    if not opts.identity or opts.virtual:
        raise ValueError("Select a physical USB device for preflight.")
    issues, warnings = [], []
    info = {"identity": opts.identity, "host": "windows" if opts.busid else "linux",
            "issues": issues, "warnings": warnings}
    try:
        if opts.busid:
            info["busid"] = opts.busid
            exe = usbipd()
            if not exe:
                raise RuntimeError("Install usbipd-win 5.x and enable WSL interop first.")
            rows = list(windows_devices(exe, internal=True))
            selected = next((row for row in rows if row["busid"] == opts.busid
                             and row["identity"] == opts.identity), None)
            if selected:
                info.update(shared=selected["shared"], attached=selected["attached"],
                            forced=selected["forced"])
                warnings.extend(filter_warnings(exe))
                if select(opts.identity, devices()):
                    issues.append("A matching device is already visible in Linux.")
                info["network_active"] = windows_network_active(opts.identity)
                if info["network_active"]:
                    issues.append("A matching Windows network adapter is up.")
            check_windows(opts, rows)
        else:
            device = wait_device(opts.identity, 0)
            info["network_active"] = linux_network_active(device)
            if info["network_active"]:
                issues.append("A network interface on this Linux USB device is up.")
    except RuntimeError as exc:
        issues.append(str(exc))
    except (OSError, ValueError, subprocess.SubprocessError):
        issues.append("Could not inspect the USB host. Check permissions and device visibility.")
    info["ready"] = not issues
    if as_json:
        print(json.dumps(info, indent=2))
    else:
        print(f"{opts.identity} on {info['host']}: " + ("checks passed" if info["ready"] else "blocked"))
        for warning in warnings:
            print("Warning:", warning)
        for issue in issues:
            print("Blocker:", issue)
        print("No changes made. Check storage and other device users separately.")
    return info["ready"]


def wait_device(identity, wait=10):
    deadline = time.monotonic() + wait
    while True:
        device = select(identity, devices())
        if device and os.access(device.node, os.R_OK | os.W_OK):
            return device
        if time.monotonic() >= deadline:
            if device:
                raise RuntimeError(f"Read/write access required for {device.node}.")
            raise RuntimeError(f"No Linux USB device matches {identity}. Run 'usb' to check visibility.")
        time.sleep(0.2)


@contextmanager
def attachment(opts, record=None):
    if not opts.identity or opts.virtual:
        yield None
        return
    with (sdk.CACHE / "usb.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another physical USB test is running for this user.") from None
        with physical(opts, record) as device:
            yield device


@contextmanager
def physical(opts, record=None):
    def note(step):
        if record:
            record(step)

    if not opts.busid:
        device = wait_device(opts.identity, 0)
        require_idle(device)
        note("existing-linux-device")
        yield device
        return
    exe = usbipd()
    if not exe:
        raise RuntimeError("Install usbipd-win 5.x and enable WSL interop first.")
    share = check_windows(opts, windows_devices(exe, internal=True))
    if select(opts.identity, devices()):
        raise RuntimeError("A matching device is already visible in Linux.")
    if windows_network_active(opts.identity):
        raise RuntimeError("A matching Windows network adapter is up. Choose an idle test device.")
    note("attach-requested")
    print(f"Attaching Windows bus {opts.busid} to WSL.", flush=True)
    try:
        subprocess.run([exe, "attach", "--wsl", "--busid", opts.busid], check=True, timeout=40)
    except (subprocess.TimeoutExpired, KeyboardInterrupt, subprocess.CalledProcessError):
        # An incomplete attach does not establish ownership of a concurrent client's device.
        note("attach-unconfirmed")
        print("USB attachment unconfirmed. Check 'usbipd list' before retrying.", flush=True)
        raise
    failure = None
    try:
        note("attached")
        device = wait_device(opts.identity)
        require_idle(device)
        note("linux-ready")
        yield device
    except BaseException as exc:
        failure = exc
        raise
    finally:
        try:
            outcome = detach_owned(exe, opts, share)
        except RuntimeError as cleanup:
            note("cleanup-unconfirmed")
            if failure is not None:
                raise RuntimeError(f"{failure or type(failure).__name__}. {cleanup}") from cleanup
            raise
        note(outcome)


def detach_owned(exe, opts, share):
    def state():
        row = next((r for r in windows_devices(exe, internal=True) if r["busid"] == opts.busid), None)
        if not row or row["identity"] != opts.identity or row["share"] != share:
            raise RuntimeError("USB device or sharing identity changed.")
        return row["attached"]

    try:
        if not state():
            return "already-detached"
        subprocess.run([exe, "detach", "--busid", opts.busid], check=True, timeout=20)
        for attempt in range(5):
            if attempt:
                time.sleep(0.25)
            if not state():
                print(f"Verified detachment of Windows bus {opts.busid}.", flush=True)
                return "detach-verified"
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        raise RuntimeError("USB cleanup unconfirmed. Check device identity with 'usbipd list'.") from exc
    raise RuntimeError("USB still attached after detach. Check 'usbipd list' before retrying.")


def qemu_device(opts, device):
    args = {"id": "kmlusb", "bus": "xhci.0", "port": "1"}
    if opts.model:
        return dict(args, driver="usb-redir", chardev="model", **{"msos-desc": False})
    if opts.tablet:
        return dict(args, driver="usb-tablet")
    if device is None or device.identity != opts.identity:
        raise RuntimeError("USB device identity changed before passthrough.")
    vendor, product = opts.identity.split(":")
    return dict(args, driver="usb-host", hostbus=device.bus, hostaddr=device.address,
                vendorid=int(vendor, 16), productid=int(product, 16),
                **{"guest-reset": False})
