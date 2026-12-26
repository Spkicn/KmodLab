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

from .releases import check_release, is_custom, version_key

CACHE = Path(f"/var/tmp/kmodlab-{os.getuid()}")
# Keep the first kernel alongside the tools for compatibility with v0.1.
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


def kernel(root):
    return check_release((root / "kernel.release").read_text().strip())


def default_release():
    selection = CACHE / "default.release"
    if selection.is_file():
        return check_release(selection.read_text().strip())
    return kernel(SDK) if SDK.exists() else None


def target_root(release):
    check_release(release)
    if SDK.exists() and kernel(SDK) == release:
        return SDK
    return CACHE / "kernels" / release


def cached_releases():
    versions = {kernel(SDK)} if SDK.exists() else set()
    for path in (CACHE / "kernels").glob("*/kernel.release"):
        if path.parent.name == kernel(path.parent):
            versions.add(path.parent.name)
    return sorted(versions, key=lambda k: (version_key(k), k), reverse=True)


def kernel_packages(k):
    return [f"linux-headers-{k.removesuffix('-generic')}", f"linux-headers-{k}",
            f"linux-image-{k}", f"linux-modules-{k}"]


def available():
    names = set(subprocess.check_output(["apt-cache", "pkgnames"], text=True).splitlines())
    candidates = {m[1] for name in names if
                  (m := re.fullmatch(r"linux-image-(7\.0\.[0-9]+-[0-9]+-generic)", name))}
    return {k for k in candidates if names.issuperset(kernel_packages(k))}


def recommended():
    deps = subprocess.check_output(["apt-cache", "depends", "linux-headers-generic"],
                                   text=True, env=dict(os.environ, LC_ALL="C"))
    match = re.search(r"Depends: linux-headers-(7\.0\.\d+-\d+-generic)\b", deps)
    if not match:
        raise RuntimeError("No Ubuntu 7.0 generic kernel found. Refresh the APT indexes.")
    return match[1]


def list_kernels(include_available):
    preflight()
    installed = set(cached_releases())
    versions = installed | (available() if include_available else set())
    default = default_release()
    print(f"{'RELEASE':26} {'STATE':12} DEFAULT")
    for k in sorted(versions, key=version_key, reverse=True):
        state = "cached" if k in installed else "indexed"
        print(f"{k:26} {state:12} {'*' if k == default else ''}".rstrip())
    if not versions:
        print("No kernels found. Try 'kernels --available' or 'setup'.")


def verify(root, tools, release):
    if kernel(root) != release:
        raise RuntimeError(f"Cached kernel does not match {release}.")
    for name in (f"boot/vmlinuz-{release}", f"usr/src/linux-headers-{release}/Makefile",
                 f"usr/lib/modules/{release}/kernel"):
        if not (root / name).exists():
            raise RuntimeError(f"Missing kernel component: {name}")
    for name in ("usr/bin/busybox", "usr/share/seabios/bios-256k.bin"):
        if not (tools / name).exists():
            raise RuntimeError(f"Missing SDK component: {name}")
    if is_custom(release):
        headers = root / "usr/src" / f"linux-headers-{release}"
        for path in (headers / "Module.symvers", headers / ".config", root / "boot" / f"config-{release}"):
            if not path.is_file():
                raise RuntimeError(f"Missing custom kernel component: {path}")
        if (headers / ".config").read_bytes() != (root / "boot" / f"config-{release}").read_bytes():
            raise RuntimeError(f"Build configuration does not match the cached kernel: {release}")
    for tool in ("qemu-system-x86_64", "x86_64-linux-gnu-gcc", "make", "zstd", "cpio", "pahole"):
        subprocess.run([tools / "usr/bin" / tool, "--version"], env=environment(tools),
                       stdout=subprocess.DEVNULL, check=True)


def use(release):
    """Change the default only after checking a complete, cached target."""
    preflight()
    with (CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        root = target_root(release)
        if not root.is_dir():
            raise RuntimeError(f"Run 'setup -k {release}' before selecting this kernel.")
        verify(root, SDK, release)
        path = CACHE / "default.tmp"
        path.write_text(release + "\n")
        path.replace(CACHE / "default.release")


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
                               "--max-time", "1200" if int(size) > 100_000_000 else "240",
                               f"{base}/pool/{path}", "-o", target])
        if proc.returncode == 0 and target.stat().st_size == int(size):
            with target.open("rb") as f:
                if hashlib.file_digest(f, "sha512").hexdigest() == digest:
                    return target
    raise RuntimeError(f"Could not download or verify {name}. Check your connection and APT indexes.")


def install(release, destination, with_tools):
    names = kernel_packages(release) + (PACKAGES if with_tools else [])
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        root = Path(tmp) / "sdk"
        root.mkdir()
        rows = subprocess.check_output(["apt-get", "--print-uris", "download", *names],
                                       cwd=tmp, env=dict(os.environ, LC_ALL="C"), text=True).splitlines()
        if len(rows) != len(names):
            raise RuntimeError("APT returned an incomplete package list.")
        print(f"Downloading and verifying {len(rows)} packages for Linux {release}...", flush=True)
        with ThreadPoolExecutor(max_workers=5) as pool:
            for package in pool.map(lambda row: fetch(row, Path(tmp)), rows):
                subprocess.run(["dpkg-deb", "-x", package, root], check=True)
        (root / "kernel.release").write_text(release + "\n")
        (root / "packages.txt").write_text("\n".join(" ".join(shlex.split(r)[1:]) for r in rows) + "\n")
        verify(root, root if with_tools else SDK, release)
        destination.parent.mkdir(exist_ok=True)
        root.rename(destination)


def setup(release=None, offline=False):
    preflight()
    with (CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        k = check_release(release) if release is not None else default_release()
        if k is None and offline:
            raise RuntimeError("No default kernel cached. Run 'setup' first.")
        k = k or recommended()
        first = not SDK.exists()
        if first and is_custom(k):
            raise RuntimeError("Run setup and kernel-build before selecting a custom kernel.")
        root = SDK if first else target_root(k)
        if root.exists():
            verify(root, SDK, k)
        elif is_custom(k):
            raise RuntimeError(f"Custom kernel {k} is not cached. Run kernel-build first.")
        elif offline:
            raise RuntimeError(f"Kernel {k} is unavailable offline. Run 'setup -k {k}' first.")
        else:
            install(k, root, with_tools=first)
        return k



def enable_usb(env, offline, *, model=False):
    """Prepare the requested QEMU USB backend without touching the system packages."""
    backend, package_name, flag, cache = (
        ("usb-redir", "libusbredirparser1t64", "--model", "usb-redir-v1") if model else
        ("usb-host", "libusb-1.0-0", "--usb", "usb-v1"))
    addon = CACHE / cache
    with (CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not addon.exists():
            if offline:
                raise RuntimeError(f"Missing {package_name}. Run 'setup {flag}' before offline use.")
            with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
                row = subprocess.check_output(
                    ["apt-get", "--print-uris", "download", package_name], cwd=tmp,
                    env=dict(os.environ, LC_ALL="C"), text=True)
                package = fetch(row, Path(tmp))
                root = Path(tmp) / "usb"
                subprocess.run(["dpkg-deb", "-x", package, root], check=True)
                root.rename(addon)
    env["LD_LIBRARY_PATH"] += f":{addon}/usr/lib/x86_64-linux-gnu"
    env["QEMU_MODULE_DIR"] = str(SDK / "usr/lib/x86_64-linux-gnu/qemu")
    subprocess.run(["qemu-system-x86_64", "-device", f"{backend},help"], env=env, check=True,
                   stdout=subprocess.DEVNULL)



def debugger(offline=False):
    """Use a verified private GDB installation without changing the system debugger."""
    preflight()
    target = CACHE / "gdb-v1"
    packages = ["gdb", "libbabeltrace1", "libdebuginfod1t64", "libipt2", "libsource-highlight4t64",
                "libsource-highlight-common", "libdw1t64", "libpython3.14", "libcurl3t64-gnutls",
                "libreadline8t64", "libncursesw6", "libjson-c5"]
    with (CACHE / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not target.exists():
            if offline:
                raise RuntimeError("GDB is not cached. Run 'setup --gdb' first.")
            with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
                root = Path(tmp) / "tools"
                rows = subprocess.check_output(["apt-get", "--print-uris", "download", *packages],
                                               cwd=tmp, env=dict(os.environ, LC_ALL="C"), text=True).splitlines()
                if len(rows) != len(packages):
                    raise RuntimeError("APT returned an incomplete debugger package list.")
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for package in pool.map(lambda row: fetch(row, Path(tmp)), rows):
                        subprocess.run(["dpkg-deb", "-x", package, root], check=True)
                subprocess.run([root / "usr/bin/gdb", "--version"], env=environment(root),
                               stdout=subprocess.DEVNULL, check=True)
                root.rename(target)
    env = environment(target)
    env["DEBUGINFOD_URLS"] = ""
    return [str(target / "usr/bin/gdb"), "-nx", "-q", "-iex", "set auto-load off",
            "-iex", "set debuginfod enabled off", "-data-directory", str(target / "usr/share/gdb")], env
