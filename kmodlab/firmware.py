# SPDX-License-Identifier: GPL-2.0-only
"""Pin local firmware by guest-relative name and verify the bytes before packaging."""
import hashlib
import os
import re
import stat
from contextlib import ExitStack

MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 64


def manifest(table):
    if not isinstance(table, dict) or not 1 <= len(table) <= MAX_FILES:
        raise ValueError(f"[firmware] must map 1 to {MAX_FILES} quoted filenames to SHA-256 digests.")
    entries = []
    names = set()
    for name, digest in sorted(table.items()):
        parts = name.split("/")
        if (len(name) > 255 or len(parts) > 16 or parts[0].startswith("regulatory.db")
                or any(not re.fullmatch(r"[A-Za-z0-9_+-][A-Za-z0-9_.+-]*", part) for part in parts)):
            raise ValueError("Use safe relative firmware names under /lib/firmware, excluding regulatory.db*.")
        if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
            raise ValueError("A firmware file cannot also be a directory.")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9A-Fa-f]{64}", digest):
            raise ValueError(f"Expected a SHA-256 digest for firmware {name}. Quote filenames containing dots.")
        names.add(name)
        entries.append((name, digest.lower()))
    return tuple(entries)


def _read(directory, name, remaining):
    # Open each component relative to a pinned directory. Never follow a symlink
    # or block on a named pipe, even if the input changes during verification.
    with ExitStack() as stack:
        def opened(part, flags, parent=None):
            fd = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | flags, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        parent = opened(directory, os.O_DIRECTORY)
        *folders, filename = name.split("/")
        for folder in folders:
            parent = opened(folder, os.O_DIRECTORY, parent)
        fd = opened(filename, os.O_NONBLOCK, parent)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a regular file for firmware {name}.")
        if not 0 < info.st_size <= remaining:
            raise ValueError(f"Empty firmware or aggregate size over 64 MiB at {name}.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError(f"Firmware size changed while reading {name}.")
        return data


def verify(directory, entries):
    payloads = {}
    remaining = MAX_BYTES
    for name, expected in entries:
        try:
            data = _read(directory, name, remaining)
        except OSError as exc:
            # Keep private input directories out of persistent failure reports.
            raise ValueError(f"Cannot read firmware {name}: {exc.strerror}.") from None
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Firmware SHA-256 mismatch for {name}.")
        payloads[name] = data
        remaining -= len(data)
    return payloads


def install(root, entries, payloads):
    lines = []
    for name, digest in entries:
        target = root / "lib/firmware" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(payloads[name])
        lines.append(f"{digest} {name}\n")
    (root / "firmware-checks").write_text("".join(lines), encoding="ascii")
