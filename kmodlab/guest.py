# SPDX-License-Identifier: GPL-2.0-only
"""Supervise a disposable QEMU guest and handle USB hotplug requests."""
import json
import os
import selectors
import socket
import subprocess
import time
from contextlib import ExitStack

from . import redir, usb
from .diagnostics import FAULT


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


def supervise(cmd, env, work, log, timeout, options, device=None, debug=None, record=None):
    endpoint = work / "monitor.sock"
    if options.identity:
        cmd += ["-device", "qemu-xhci,id=xhci",
                "-qmp", f"unix:{endpoint},server=on,wait=off"]
    if debug:
        cmd += ["-gdb", f"unix:{debug.endpoint},server=on,wait=off"]
    deadline = time.monotonic() + timeout
    monitor = None
    state = "initial"
    with ExitStack() as stack:
        writer = stack.enter_context(log.open("wb"))
        selector = stack.enter_context(selectors.DefaultSelector())
        sock = stack.enter_context(socket.socket(socket.AF_UNIX))
        backend = None
        if options.model:
            backend = redir.Backend(options.model, work, log.parent)
            stack.callback(backend.close)
            cmd += ["-chardev", f"socket,id=model,path={backend.path}"]
        wait_hotplug = bool(options.identity and not options.model)
        proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE if debug or wait_hotplug else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        pending = b""
        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            if backend:
                backend.connect(selector)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(f"Guest timed out after {timeout} seconds. See serial.log.")
                wait = remaining
                if backend:
                    # Wake for the next model deadline without sleeping the loop.
                    due = backend.remaining()
                    if due is not None:
                        wait = min(wait, due)
                ready = selector.select(max(wait, 0))
                if backend and any(key.fileobj is backend.stream for key, _ in ready):
                    backend.read(selector)
                    if state == "await-read" and backend.batch and backend.batch.phase == "armed":
                        backend.remove()
                        state = "removed"
                if backend:
                    backend.service()
                if not ready:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"Guest timed out after {timeout} seconds. See serial.log.")
                    continue
                if not any(key.fileobj is proc.stdout for key, _ in ready):
                    continue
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
                    if options.asynchronous and "KML_FAIL" in line and (fault := FAULT.search(line)):
                        raise RuntimeError(f"Guest failure: {fault[0]}")
                    if debug:
                        debug.marker(line, proc.stdin, deadline)
                    if not options.identity:
                        continue
                    sock.settimeout(min(5, remaining))
                    if line == "KML_USB_READY" and state == "initial":
                        sock.connect(str(endpoint))
                        monitor = Monitor(sock)
                        if not options.virtual:
                            # Enter after guest init, exit after the QEMU process has stopped.
                            device = stack.enter_context(usb.attachment(options, record))
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise RuntimeError("Guest timed out during USB attachment.")
                            sock.settimeout(min(5, remaining))
                            if usb.wait_device(options.identity, 0) != device:
                                raise RuntimeError("USB device changed before QEMU hotplug.")
                            usb.require_idle(device)
                        monitor.command("device_add", **usb.qemu_device(options, device))
                        if wait_hotplug:
                            proc.stdin.write(b"plugged\n")
                            proc.stdin.flush()
                        if not options.virtual and record:
                            record("qemu-added")
                        state = "connected"
                    elif options.asynchronous and line.startswith("KML_ASYNC_NEXT ") and state == "removed":
                        if backend.replay.cycle >= options.sessions:
                            raise RuntimeError("Extra async USB session.")
                        backend.plug()
                        state = "connected"
                    elif (options.replug or options.asynchronous) and line == "KML_USB_REMOVE" and state == "connected":
                        if backend and backend.batch and backend.batch.phase != "armed":
                            state = "await-read"
                            continue
                        if backend:
                            backend.remove()
                        else:
                            monitor.remove()
                        state = "removed"
                    elif options.replug and not options.asynchronous and line == "KML_USB_ABSENT" and state == "removed":
                        if backend:
                            backend.plug()
                            state = "reconnected"
                            continue
                        if not options.virtual:
                            current = usb.wait_device(options.identity, min(5, remaining))
                            if current.port != device.port:
                                raise RuntimeError("USB port changed during reconnect.")
                            usb.require_idle(current)
                            device = current
                        monitor.command("device_add", **usb.qemu_device(options, device))
                        state = "reconnected"
            if backend and not proc.returncode:
                # Report the first guest failure before checking for missing follow-up requests.
                fault = FAULT.search(log.read_text(errors="replace"))
                if fault:
                    raise RuntimeError(f"Guest failure: {fault[0]}")
                backend.replay.complete()
                if backend.batch and backend.batch.phase != "removed":
                    raise RuntimeError("Async USB device did not disconnect.")
                if backend.replay.cycle != options.sessions:
                    raise RuntimeError("Incorrect number of protocol sessions.")
            if proc.returncode:
                raise RuntimeError(f"QEMU exited with status {proc.returncode}. See serial.log.")
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            if backend and not backend.replay.error:
                backend.replay.error = str(exc)
            raise
        finally:
            if monitor:
                monitor.stream.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
            if proc.stdin:
                proc.stdin.close()
