# SPDX-License-Identifier: GPL-2.0-only
"""Supervise a disposable QEMU guest and handle USB hotplug requests."""
import json
import os
import selectors
import socket
import subprocess
import time

from . import usb


class Monitor:
    """One in-flight QMP command at a time on a private Unix socket."""

    def __init__(self, sock):
        self.sock = sock
        self.stream = sock.makefile("rb")
        self.deleted = False
        if "QMP" not in self.receive():
            raise RuntimeError("Expected a QMP greeting.")
        self.command("qmp_capabilities")

    def receive(self):
        line = self.stream.readline()
        if not line:
            raise RuntimeError("QEMU closed its monitor socket.")
        obj = json.loads(line)
        if obj.get("event") == "DEVICE_DELETED" and obj["data"].get("device") == "kmlusb":
            self.deleted = True
        return obj

    def command(self, name, **arguments):
        request = json.dumps({"execute": name, "arguments": arguments})
        self.sock.sendall((request + "\n").encode())
        while True:
            obj = self.receive()
            if "error" in obj:
                raise RuntimeError(f"QMP {name}: {obj['error']['desc']}")
            if "return" in obj:
                return

    def remove(self):
        self.deleted = False
        self.command("device_del", id="kmlusb")
        while not self.deleted:
            self.receive()


def supervise(cmd, env, work, log, timeout, options, device, debug=None):
    endpoint = work / "monitor.sock"
    if options.identity:
        cmd += ["-device", "qemu-xhci,id=xhci",
                "-qmp", f"unix:{endpoint},server=on,wait=off"]
    if debug:
        cmd += ["-gdb", f"unix:{debug.endpoint},server=on,wait=off"]
    deadline = time.monotonic() + timeout
    monitor = None
    state = "initial"
    with log.open("wb") as writer, selectors.DefaultSelector() as selector, socket.socket(socket.AF_UNIX) as sock:
        proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE if debug else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        pending = b""
        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise RuntimeError(f"Guest timed out after {timeout} seconds. See serial.log.")
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    proc.wait(timeout=max(0.1, deadline - time.monotonic()))
                    break
                writer.write(chunk)
                writer.flush()
                parts = (pending + chunk).split(b"\n")
                pending = parts.pop()
                for raw in parts:
                    line = raw.rstrip(b"\r").decode(errors="replace")
                    if options.live or (line.startswith("KML_") and not line.startswith("KML_URB ")):
                        print(line, flush=True)
                    if debug:
                        debug.marker(line, proc.stdin, deadline)
                    if not options.identity:
                        continue
                    sock.settimeout(min(5, remaining))
                    if line == "KML_USB_READY" and state == "initial":
                        sock.connect(str(endpoint))
                        monitor = Monitor(sock)
                        if not options.tablet and usb.wait_device(options.identity, 0) != device:
                            raise RuntimeError("USB device changed while the guest was booting.")
                        monitor.command("device_add", **usb.qemu_device(options, device))
                        state = "connected"
                    elif options.replug and line == "KML_USB_REMOVE" and state == "connected":
                        monitor.remove()
                        state = "removed"
                    elif options.replug and line == "KML_USB_ABSENT" and state == "removed":
                        if not options.tablet:
                            current = usb.wait_device(options.identity, min(5, remaining))
                            if current.port != device.port:
                                raise RuntimeError("USB port changed during reconnect.")
                            device = current
                        monitor.command("device_add", **usb.qemu_device(options, device))
                        state = "reconnected"
            if proc.returncode:
                raise RuntimeError(f"QEMU exited with status {proc.returncode}. See serial.log.")
        finally:
            if monitor:
                monitor.stream.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
            if proc.stdin:
                proc.stdin.close()
