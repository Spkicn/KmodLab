# SPDX-License-Identifier: GPL-2.0-only
"""Build a local SDK from Ubuntu packages without installing them system-wide."""
import fcntl
import hashlib
import os
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

CACHE = Path(f"/var/tmp/kmodlab-{os.getuid()}")
SDK = CACHE / "ubuntu-26.04-amd64-v1"
REQUIRED = "apt-cache apt-get curl dpkg-deb modinfo as ld nm objcopy perl bc awk".split()
PACKAGES = """
make gcc gcc-x86-64-linux-gnu gcc-15 gcc-15-x86-64-linux-gnu cpp-15-x86-64-linux-gnu
libgcc-15-dev libisl23 libmpc3 libdw1t64 pahole libbpf1 libdwarves1
qemu-system-x86 qemu-system-common qemu-system-data seabios busybox-static cpio zstd
libjpeg-turbo8 libpmem1 libfdt1 libnuma1 librdmacm1t64 libibverbs1 libslirp0
libaio1t64 liburing2 libdaxctl1 libndctl6 libnl-3-200 libnl-route-3-200 wireless-regdb
libpixman-1-0 libpng16-16t64 libsasl2-2 libfuse3-4 libglib2.0-0t64 libmpfr6
""".split()


def preflight():
    osinfo = platform.freedesktop_os_release()
    if (osinfo["ID"], osinfo["VERSION_ID"], platform.machine()) != ("ubuntu", "26.04", "x86_64"):
        raise RuntimeError("Automatic SDK setup requires Ubuntu 26.04 on x86_64.")
    missing = [name for name in REQUIRED if not shutil.which(name)]
    if missing:
        raise RuntimeError("Missing commands (see README.md): " + ", ".join(missing))
    CACHE.mkdir(mode=0o700, exist_ok=True)
    if CACHE.is_symlink() or CACHE.stat().st_uid != os.getuid() or CACHE.stat().st_mode & 0o077:
        raise RuntimeError(f"Check the ownership and permissions of {CACHE}. It must be a private directory.")


def environment(sdk=SDK):
    return dict(os.environ, PATH=f"{sdk}/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                LD_LIBRARY_PATH=str(sdk / "usr/lib/x86_64-linux-gnu"), LC_ALL="C")


def kernel(sdk=SDK):
    version = (sdk / "kernel.release").read_text().strip()
    if not re.fullmatch(r"7\.0\.\d+-\d+-generic", version):
        raise RuntimeError("Invalid kernel release in the SDK cache.")
    return version


def verify(sdk=SDK):
    k = kernel(sdk)
    for name in (f"boot/vmlinuz-{k}", f"usr/src/linux-headers-{k}/Makefile",
                 f"usr/lib/modules/{k}/kernel", "usr/bin/busybox", "usr/share/seabios/bios-256k.bin"):
        if not (sdk / name).exists():
            raise RuntimeError(f"Missing SDK component: {name}")
    for tool in ("qemu-system-x86_64", "x86_64-linux-gnu-gcc", "make", "zstd", "cpio", "pahole"):
        subprocess.run([sdk / "usr/bin" / tool, "--version"], env=environment(sdk),
                       stdout=subprocess.DEVNULL, check=True)
    return k


def fetch(row, dest):
    uri, name, size, checksum = shlex.split(row)
    digest = checksum.removeprefix("SHA512:")
    path = urlsplit(uri).path.partition("/pool/")[2]
    if not (path and re.fullmatch(r"[a-f0-9]{128}", digest)
            and name == Path(name).name and name.endswith(".deb")):
        raise RuntimeError(f"Unsupported APT package entry: {name}")
    target = dest / name
    for base in ("https://archive.ubuntu.com/ubuntu", "https://mirrors.ustc.edu.cn/ubuntu"):
        proc = subprocess.run(["curl", "-fsSL", "--proto", "=https", "--connect-timeout", "12",
                               "--max-time", "240", f"{base}/pool/{path}", "-o", target])
        if proc.returncode == 0 and target.stat().st_size == int(size):
            with target.open("rb") as f:
                if hashlib.file_digest(f, "sha512").hexdigest() == digest:
                    return target
    raise RuntimeError(f"Could not download or verify {name}. Check your connection and APT indexes.")


def setup():
    preflight()
    with (CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if SDK.exists():
            return verify()
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            root = Path(tmp) / "sdk"
            root.mkdir()
            env = dict(os.environ, LC_ALL="C")
            deps = subprocess.check_output(["apt-cache", "depends", "linux-headers-generic"],
                                           text=True, env=env)
            match = re.search(r"Depends: linux-headers-(7\.0\.\d+-\d+-generic)\b", deps)
            if not match:
                raise RuntimeError("Ubuntu 7.0 generic kernel headers are unavailable. Refresh the APT indexes.")
            k = match[1]
            names = [f"linux-headers-{k.removesuffix('-generic')}", f"linux-headers-{k}",
                     f"linux-image-{k}", f"linux-modules-{k}", *PACKAGES]
            rows = subprocess.check_output(["apt-get", "--print-uris", "download", *names],
                                           cwd=tmp, env=env, text=True).splitlines()
            if len(rows) != len(names):
                raise RuntimeError("APT returned an incomplete package list.")
            print(f"Downloading and verifying {len(rows)} packages for Linux {k}...", flush=True)
            with ThreadPoolExecutor(max_workers=5) as pool:
                for package in pool.map(lambda row: fetch(row, Path(tmp)), rows):
                    subprocess.run(["dpkg-deb", "-x", package, root], check=True)
            (root / "kernel.release").write_text(k + "\n")
            (root / "packages.txt").write_text("\n".join(" ".join(shlex.split(r)[1:]) for r in rows) + "\n")
            verify(root)
            root.rename(SDK)
            return k
