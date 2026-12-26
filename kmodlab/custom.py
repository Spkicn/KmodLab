# SPDX-License-Identifier: GPL-2.0-only
"""Build an isolated Linux 7.0 guest with instrumentation and matching Kbuild files."""
import bz2
import fcntl
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import sdk

PACKAGES = ("linux-source-7.0.0", "flex", "bison", "m4", "libc6-dev=2.43-2ubuntu2", "linux-libc-dev",
            "libelf-dev", "zlib1g-dev", "libssl-dev")


def tools(offline):
    root = sdk.CACHE / "kernel-tools-v1"
    if root.exists():
        return root
    if offline:
        raise RuntimeError("Kernel sources and build tools are missing. Run kernel-build online once.")
    with tempfile.TemporaryDirectory(dir=sdk.CACHE) as tmp:
        dest = Path(tmp)
        rows = subprocess.check_output(["apt-get", "--print-uris", "download", *PACKAGES],
                                       text=True, cwd=tmp, env=dict(os.environ, LC_ALL="C")).splitlines()
        if len(rows) != len(PACKAGES):
            raise RuntimeError("Incomplete kernel build package list.")
        print("Downloading verified build tools and Ubuntu Linux source...", flush=True)
        cache = sdk.CACHE / "kernel-downloads"
        cache.mkdir(exist_ok=True)

        def download(row):
            _, name, size, sha = shlex.split(row)
            path = cache / name
            if path.parent != cache:
                raise RuntimeError("Invalid package name.")
            if path.exists() and path.stat().st_size == int(size):
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha512").hexdigest() == sha.removeprefix("SHA512:"):
                        return path, row
            return sdk.fetch(row, cache), row

        with ThreadPoolExecutor(max_workers=5) as pool:
            packages = list(pool.map(download, rows))
        rows = [row for _, row in packages]
        for package, _ in packages:
            subprocess.run(["dpkg-deb", "-x", package, dest / "tools"], check=True)
        (dest / "tools/packages.txt").write_text("\n".join(rows) + "\n")
        (dest / "tools").rename(root)
    return root


def environment():
    env = sdk.environment()
    prefix = sdk.CACHE / "kernel-tools-v1/usr"
    env["PATH"] = f"{prefix}/bin:{env['PATH']}"
    env["BISON_PKGDATADIR"] = str(prefix / "share/bison")
    env["M4"] = str(prefix / "bin/m4")
    env["LIBRARY_PATH"] = str(prefix / "lib/x86_64-linux-gnu")
    env["C_INCLUDE_PATH"] = f"{prefix}/include/x86_64-linux-gnu:{prefix}/include"
    env["KBUILD_BUILD_USER"] = "kmodlab"
    env["KBUILD_BUILD_HOST"] = "guest"
    return env


def features(text):
    options = set(text.splitlines())
    return {label: f"CONFIG_{key}=y" in options for label, key in
            (("kasan", "KASAN"), ("kmemleak", "DEBUG_KMEMLEAK"), ("lockdep", "PROVE_LOCKING"))}


def config(fragment):
    base = Path(__file__).with_name("debug.config").read_text()
    extra = {}
    if fragment:
        for line in fragment.read_text().splitlines():
            line = line.strip()
            if match := re.fullmatch(r"# (CONFIG_[A-Za-z0-9_]+) is not set", line):
                line = match[1] + "=n"
            if not line or line.startswith("#"):
                continue
            if not re.fullmatch(r'CONFIG_[A-Za-z0-9_]+=(?:y|m|n|\d+|0x[0-9a-fA-F]+)', line):
                raise ValueError(f"Invalid config fragment line: {line}")
            key, value = line.split("=")
            if key in extra or key in ("CONFIG_LOCALVERSION", "CONFIG_LOCALVERSION_AUTO"):
                raise ValueError(f"Duplicate or reserved option: {key}")
            extra[key] = value
    lines = [line for line in base.splitlines() if line.partition("=")[0] not in extra]
    return "\n".join(lines + [f"{k}={v}" for k, v in extra.items()]) + "\n", extra


def build(name="debug", jobs=8, fragment=None, offline=False):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,19}", name) or not 1 <= jobs <= 64:
        raise ValueError("Use a short lowercase kernel name and 1 to 64 jobs.")
    settings, extra = config(fragment)
    settings += f'CONFIG_LOCALVERSION="-kml-{name}"\n'
    sdk.setup(offline=offline)
    with (sdk.CACHE / "kernel-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prefix = tools(offline)
        archives = [p for p in (prefix / "usr/src").rglob("linux-source-*.tar.*") if not p.is_symlink()]
        if len(archives) != 1:
            raise RuntimeError("Expected one Linux source archive.")
        root = sdk.CACHE / "builds" / name
        root.mkdir(parents=True, exist_ok=True)
        requested = root / "requested.config"
        if (root / "ready").exists():
            if requested.read_text() != settings:
                raise ValueError("Configuration changed. Choose a new --name to preserve the previous build.")
            release = (root / "ready").read_text().strip()
            sdk.setup(release, offline=True)
            print(f"Kernel ready: {release}", flush=True)
            return release
        requested.write_text(settings)
        tree = root / "tree"
        if not tree.exists():
            print("Extracting guest kernel sources...", flush=True)
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                source = Path(tmp) / "source"
                source.mkdir()
                with bz2.open(archives[0]) as data, subprocess.Popen(
                        ["tar", "-xf", "-", "-C", source, "--strip-components=1"], stdin=subprocess.PIPE) as proc:
                    shutil.copyfileobj(data, proc.stdin, 1024 * 1024)
                    proc.stdin.close()
                    if proc.wait():
                        raise RuntimeError("Kernel source extraction failed.")
                source.rename(tree)
        # Ubuntu's development package uses absolute paths in its ld script.
        lib = prefix / "usr/lib/x86_64-linux-gnu"
        script = lib / "libc.so"
        old = "/usr/lib/x86_64-linux-gnu/libc_nonshared.a"
        content = script.read_text()
        if old in content and str(lib / "libc_nonshared.a") not in content:
            script.write_text(content.replace(old, str(lib / "libc_nonshared.a")))
        for stem, soname in (("elf", "elf.so.1"), ("z", "z.so.1"), ("crypto", "crypto.so.3")):
            link = lib / f"lib{stem}.so"
            if link.is_symlink() and not link.exists():
                link.unlink()
                link.symlink_to(f"/usr/lib/x86_64-linux-gnu/lib{soname}")
        env = environment()
        log = root / "build.log"
        print(f"Building kernel {name} with {jobs} jobs. Log: {log}", flush=True)

        def make(*args):
            with log.open("ab") as stream:
                result = subprocess.run(["make", f"-j{jobs}", *args], cwd=tree, env=env,
                                        stdout=stream, stderr=subprocess.STDOUT)
            if result.returncode:
                raise RuntimeError(f"Kernel build failed. See {log}\n{log.read_text(errors='replace')[-2000:]}")

        make(f"KCONFIG_ALLCONFIG={requested}", "allnoconfig")
        resolved = (tree / ".config").read_text().splitlines()
        required = ("64BIT MODULES MODULE_UNLOAD BLK_DEV_INITRD SERIAL_8250_CONSOLE PROC_FS SYSFS "
                    "DEVTMPFS BINFMT_ELF BINFMT_SCRIPT TTY NET USB USB_XHCI_HCD USB_XHCI_PCI "
                    "DEBUG_FS KALLSYMS").split()
        needed = {f"CONFIG_{key}": "y" for key in required}
        for flag in ("KASAN", "DEBUG_KMEMLEAK", "PROVE_LOCKING"):
            needed[f"CONFIG_{flag}"] = "y"
        for key, value in extra.items():
            if key in needed and key not in ("CONFIG_KASAN", "CONFIG_DEBUG_KMEMLEAK", "CONFIG_PROVE_LOCKING") and value != "y":
                raise ValueError(f"Required setting: {key}=y")
            needed[key] = value
        missing = [k for k, v in needed.items() if (f"# {k} is not set" if v == "n" else f"{k}={v}") not in resolved]
        if missing:
            raise ValueError("Unresolved kernel settings: " + ", ".join(missing))
        make("bzImage", "modules")
        release = (tree / "include/config/kernel.release").read_text().strip()
        if not re.fullmatch(r"7\.0\.[0-9]+-kml-" + re.escape(name), release):
            raise RuntimeError(f"Unexpected custom release: {release}")
        target = sdk.CACHE / "kernels" / release
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            sdk.verify(target, sdk.SDK, release)
            if (target / "boot" / f"config-{release}").read_bytes() != (tree / ".config").read_bytes():
                raise RuntimeError("A cached kernel already uses this release with a different configuration.")
        else:
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                staging = Path(tmp) / "kernel"
                (staging / "boot").mkdir(parents=True)
                (staging / "usr/src").mkdir(parents=True)
                (staging / "usr/src" / f"linux-headers-{release}").symlink_to(tree)
                (staging / "usr/lib/modules" / release / "kernel").mkdir(parents=True)
                make("modules_install", f"INSTALL_MOD_PATH={staging}/usr", "DEPMOD=true")
                shutil.copy(tree / "arch/x86/boot/bzImage", staging / "boot" / f"vmlinuz-{release}")
                shutil.copy(tree / ".config", staging / "boot" / f"config-{release}")
                (staging / "kernel.release").write_text(release + "\n")
                staging.rename(target)
        (root / "ready").write_text(release + "\n")
        print(f"Kernel ready: {release}", flush=True)
        return release
