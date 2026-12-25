# SPDX-License-Identifier: GPL-2.0-only
"""Attach GDB only after Linux has relocated the target module."""
import fcntl
import os
import re
import subprocess
import time

from . import sdk


def validate(symbol, wait, count):
    if symbol and not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", symbol):
        raise ValueError("--break-at expects a C function name.")
    if (symbol or wait) and count != 1:
        raise ValueError("Select one kernel with -k when using GDB.")


def client(mi=False):
    cmd, env = sdk.debugger(offline=True)
    script = sdk.CACHE / "active.gdb"
    if not script.is_file():
        raise RuntimeError("Start a test with --wait-gdb first.")
    cmd += ["-x", str(script)]
    if mi:
        cmd += ["--interpreter=mi2"]
    os.execve(cmd[0], cmd, env)


class Session:
    def __init__(self, project, work, out, offline):
        self.project = project
        self.work = work
        self.log = out / "gdb.log"
        self.endpoint = work / "gdb.sock"
        self.armed = work / "armed"
        self.sections = {}
        self.cmd, self.env = sdk.debugger(offline)
        self.proc = self.lock = None

    def commands(self):
        if not self.sections.get(".text"):
            raise RuntimeError("No module text address in the guest log.")
        ko = self.work / "src" / (self.project.name + ".ko")
        symbol = self.project.break_at
        other = "".join(f" -s {name} {addr:#x}" for name, addr in self.sections.items()
                        if name != ".text" and addr)
        path = str(self.project.source)
        if any(char in path for char in "\r\n"):
            raise ValueError("GDB source paths cannot contain newlines.")
        path = path.replace("\\", "\\\\").replace('"', '\\"')
        lines = [
            "set pagination off", "set confirm off", "set architecture i386:x86-64",
            f'set substitute-path /kmodlab/src "{path}"',
            f"target remote {self.endpoint}",
            f"add-symbol-file {ko} {self.sections['.text']:#x}{other}",
        ]
        if symbol:
            lines += [f"hbreak *{symbol}"]
        lines += [f"python open('{self.armed}', 'w').close()"]
        if symbol:
            lines += ["continue", f'if $pc != (void *) &{symbol}', "  quit 2", "end",
                      f'printf "KML_BREAK {symbol}\\n"', "info line *$pc", "bt 6", "detach"]
        return "\n".join(lines) + "\n"

    def marker(self, line, stdin, deadline):
        match = re.fullmatch(r"KML_SECTION (\.[\w.]+) (0x[0-9a-fA-F]+)", line)
        if match:
            self.sections[match[1]] = int(match[2], 16)
        if line != "KML_DEBUG_READY" or self.proc or self.lock:
            return
        script = self.work / "session.gdb"
        script.write_text(self.commands())
        if self.project.wait_gdb:
            self.lock = (sdk.CACHE / "debug.lock").open("a")
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.lock.close()
                self.lock = None
                raise RuntimeError("A second interactive session cannot share this SDK.") from None
            script.replace(sdk.CACHE / "active.gdb")
            print("GDB ready. Run 'python3 -m kmodlab gdb' in another terminal or attach from VS Code.",
                  flush=True)
        else:
            with self.log.open("wb") as output:
                self.proc = subprocess.Popen(self.cmd + ["-batch", "-x", script], env=self.env,
                                             stdout=output, stderr=subprocess.STDOUT)
        while not self.armed.exists():
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError("GDB could not arm the breakpoint. See gdb.log.")
            if time.monotonic() > deadline:
                raise RuntimeError("Timed out waiting for GDB to attach.")
            time.sleep(0.05)
        stdin.write(b"go\n")
        stdin.flush()

    def finish(self):
        if self.project.wait_gdb:
            if not self.armed.exists():
                raise RuntimeError("GDB did not attach.")
            return
        if not self.proc:
            raise RuntimeError("Guest did not reach the debugger. See serial.log.")
        code = self.proc.wait(timeout=5)
        text = self.log.read_text(errors="replace")
        marker = f"KML_BREAK {self.project.break_at}"
        if code or marker not in text.splitlines():
            raise RuntimeError(f"Breakpoint {self.project.break_at} was not hit. See gdb.log.")
        print(marker, flush=True)

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        if self.lock:
            (sdk.CACHE / "active.gdb").unlink(missing_ok=True)
            self.lock.close()
