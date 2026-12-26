# SPDX-License-Identifier: GPL-2.0-only
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path

from . import async_usb, custom, debugger, diagnostics, ethernet, firmware, guest, parameters, sdk, station, usb, wifi
from .releases import is_custom
from .report import matrix as report_html
from .project import load_order, validate_log


def build(project, work, out, version, env):
    src = work / "src"
    if sdk.CACHE.is_relative_to(project.source):
        raise ValueError("Choose a module.source directory that does not contain the SDK cache.")
    ignore = shutil.ignore_patterns(".git", "runs", "*.ko", "*.o", "*.mod", "*.mod.c",
                                    ".*.cmd", "Module.symvers", "modules.order", ".tmp_versions")
    shutil.copytree(project.source, src, ignore=ignore, symlinks=True)
    headers = sdk.target_root(version) / "usr/src" / f"linux-headers-{version}"
    cmd = ["make", "-j4", "-C", headers, f"M={src}", "CC=gcc" if is_custom(version) else "CC=x86_64-linux-gnu-gcc",
           f"KCFLAGS=-g -fdebug-prefix-map={src}=/kmodlab/src", "modules"]
    with (out / "build.log").open("wb") as f:
        result = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.STDOUT)
    if result.returncode:
        print((out / "build.log").read_text(errors="replace")[-3000:])
        result.check_returncode()
    ko = src / (project.name + ".ko")
    if not ko.is_file():
        raise RuntimeError(f"Kbuild did not produce {ko.name}. Check module.name and obj-m.")
    info = subprocess.check_output(["modinfo", ko], text=True, env=env)
    (out / "modinfo.txt").write_text(info)
    parameters.check_names(project.params, info)
    fields = [s.partition(":") for s in info.splitlines()]
    meta = {k: v.strip() for k, _, v in fields}
    if meta.get("name") != project.module or not meta.get("vermagic", "").startswith(version + " "):
        raise RuntimeError("The module name or kernel release does not match the build target.")
    if project.alias_prefix and not any(
            k == "alias" and v.strip().startswith(project.alias_prefix) for k, _, v in fields):
        raise RuntimeError(f"No module alias starts with {project.alias_prefix!r}.")
    return Path(shutil.copyfile(ko, out / ko.name))


def write_lines(path, values):
    path.write_text("".join(x + "\n" for x in values))


def initramfs(project, ko, work, version, env, payloads=None):
    root = work / "root"
    for sub in ("bin", "proc", "sys", "dev", "lib/firmware"):
        (root / sub).mkdir(parents=True)
    (root / "init").write_text(Path(__file__).with_name("init.sh").read_text())
    (root / "init").chmod(0o755)
    shutil.copy(sdk.SDK / "usr/bin/busybox", root / "bin")
    (root / "bin/sh").symlink_to("busybox")
    for f in (sdk.SDK / "lib/firmware").glob("regulatory.db*"):
        shutil.copy(f, root / "lib/firmware")
    if payloads:
        firmware.install(root, project.firmware, payloads)
    modules = sdk.target_root(version) / "usr/lib/modules" / version / "kernel"
    index = {p.name.removesuffix(".zst").removesuffix(".ko").replace("-", "_"): p
             for p in modules.rglob("*.ko*") if p.name.endswith((".ko", ".ko.zst"))}

    def unpack(name):
        dest = root / (name + ".ko")
        if name == project.module and not project.wifi_lab:
            shutil.copyfile(ko, dest)
        elif name in index and index[name].suffix == ".ko":
            shutil.copyfile(index[name], dest)
        elif name in index:
            with dest.open("wb") as f:
                subprocess.run(["zstd", "-dc", index[name]], env=env, stdout=f, check=True)
        else:
            raise RuntimeError(f"The Ubuntu kernel package does not include dependency {name}.")
        deps = subprocess.check_output(["modinfo", "-F", "depends", dest], env=env, text=True)
        return [d for d in deps.strip().split(",") if d]

    order = load_order(project.module, unpack)
    if project.wifi_lab or project.station:
        if project.wpa2:
            config = (sdk.target_root(version) / "boot" / f"config-{version}").read_text().splitlines()
            for algorithm in ("ccm", "cmac"):
                option = "CONFIG_CRYPTO_" + algorithm.upper()
                if option + "=m" in config:
                    extra = load_order(algorithm, unpack)
                    order = [m for m in extra if m not in order] + order
                elif option + "=y" not in config:
                    raise RuntimeError(f"WPA2 requires {option} in the guest.")
        wifi.install(root, project.wifi_fault, physical=bool(project.station), wpa=project.wpa2)
        station.install(root, project)
    if project.kmemleak:
        (root / "scan-leaks").touch()
    if project.usb_trace:
        config = sdk.target_root(version) / "boot" / f"config-{version}"
        built_in = config.exists() and "CONFIG_USB_MON=y" in config.read_text().splitlines()
        if "usbmon" not in order and not built_in:
            extra = load_order("usbmon", unpack)
            order = [m for m in extra if m not in order] + order
        (root / "trace-usb").touch()
    if project.break_at or project.wait_gdb:
        write_lines(root / "debug-module", [project.module])
    if project.params:
        write_lines(root / "parameter-target", [project.module])
        write_lines(root / "parameters", [f"{key}={value}" for key, value in project.params])
    write_lines(root / "load-order", order)
    write_lines(root / "checks", project.sysfs)
    write_lines(root / "interface", [project.interface] if project.interface else [])
    opts = project.usb
    if opts.asynchronous:
        write_lines(root / "async-cycles", [str(opts.sessions)])
    if opts.model and opts.model.network:
        net = opts.model.network
        check = work / "checker"
        check.mkdir()
        shutil.copy(Path(__file__).with_name("kmlcheck.c"), check)
        (check / "Kbuild").write_text("obj-m := kmlcheck.o\n")
        headers = sdk.target_root(version) / "usr/src" / f"linux-headers-{version}"
        with (ko.parent / "build.log").open("ab") as log:
            subprocess.run(["make", "-s", "-C", headers, f"M={check}", "CC=gcc" if is_custom(version) else "CC=x86_64-linux-gnu-gcc",
                            "modules"], env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        shutil.copy(check / "kmlcheck.ko", root)
        # The guest must independently check every full-length reply, including corruption tests.
        plan = net.plan.replace("C", "E")
        write_lines(root / "ethernet", [f"{project.interface} {net.mac} {net.mtu} {net.size} {plan}"])
    if opts.identity:
        if not opts.model:
            (root / "wait-hotplug").touch()
        if project.usb_ready:
            write_lines(root / "usb-ready-path", [project.usb_ready])
        write_lines(root / "usb-check", [f"{opts.identity} {project.module} "
                                         f"{int(opts.require_bound)} {int(opts.replug)}"])
    files = [".", *(str(f.relative_to(root)) for f in sorted(root.rglob("*")))]
    with (work / "initrd").open("wb") as archive:
        subprocess.run(["cpio", "--quiet", "-o", "-H", "newc"], cwd=root, env=env,
                       input=("\n".join(files) + "\n").encode(), stdout=archive, check=True)
    return order


def boot(project, work, out, version, env, order, debug=None, record=None):
    cmd = ["qemu-system-x86_64", "-accel", "tcg", "-cpu", "max", "-m", "1536" if is_custom(version) else "768", "-smp", "2",
           "-nodefaults", "-no-reboot", "-display", "none", "-nic", "none", "-monitor", "none",
           "-serial", "stdio", "-L", sdk.SDK / "usr/share/qemu",
           "-bios", sdk.SDK / "usr/share/seabios/bios-256k.bin",
           "-kernel", sdk.target_root(version) / "boot" / f"vmlinuz-{version}", "-initrd", work / "initrd",
           "-append", "console=ttyS0 panic=1 oops=panic" + (" kmemleak=on" if project.kmemleak else "")]
    log = out / "serial.log"
    try:
        guest.supervise(cmd, env, work, log, project.timeout, project.usb, debug=debug, record=record)
        if debug:
            debug.finish()
    finally:
        if debug:
            debug.close()
    text = log.read_text(errors="replace")
    validate_log(text, version, project, order)
    if project.usb_trace and ("KML_TRACE_DONE" not in text.splitlines() or not diagnostics.trace(text)):
        raise RuntimeError("Missing or incomplete USB transfer trace.")
    return [line for line in text.splitlines() if line.startswith("KML_USB_")]


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def run_one(action, project, out, release, offline):
    out.mkdir(exist_ok=True)
    status = {"action": action, "module": project.name, "status": "running", "stage": "setup"}

    if project.wifi_lab and (project.usb.identity or project.name != wifi.MODULE or
                             project.interface or project.params or project.firmware_dir is not None):
        raise ValueError("Wi-Fi lab runs only with the isolated simulated radios.")
    station.check(project, project.usb)
    if project.prepare_only:
        status["action"] = "prepare"
    if project.station and action != "test":
        raise ValueError("A physical Wi-Fi profile requires a driver test.")
    if project.wifi_lab != (action == "wifi"):
        raise ValueError("Wi-Fi mode requires the built-in radio project.")
    if project.params and action == "test":
        status["parameters"] = dict(project.params)
    if release is not None:
        status["kernel"] = release

    def save():
        if (out / "protocol.json").is_file():
            status["protocol"] = json.loads((out / "protocol.json").read_text())
            if project.usb.asynchronous:
                status["async"] = async_usb.evidence(
                    project.usb.model.batch, project.usb.sessions, diagnostics.read(out / "serial.log"),
                    status["protocol"]["async"])
        if project.usb.model and project.usb.model.network and (out / "serial.log").is_file():
            serial = diagnostics.read(out / "serial.log")
            status["ethernet"] = ethernet.evidence(project.usb.model.network, project.interface, serial)
        if project.wifi_lab or project.station:
            status["wifi"] = wifi.evidence(diagnostics.read(out / "serial.log"), project.wifi_fault,
                                           bool(project.station), project.throughput, project.min_mbps,
                                           project.wpa2, project.bidirectional, project.min_upload_mbps)
        save_json(out / "status.json", status)
        if status["status"] in ("passed", "failed"):
            try:
                diagnostics.analyze(out, status)
                print(f"Report: {out / 'report.html'}", flush=True)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"Could not generate report: {error}", flush=True)

    save()
    try:
        payloads = None
        if action == "test" and project.firmware_dir is not None:
            status["stage"] = "firmware"
            save()
            payloads = firmware.verify(project.firmware_dir, project.firmware)
            status["firmware"] = [{"name": name, "sha256": digest, "bytes": len(payloads[name])}
                                  for name, digest in project.firmware]
            print(f"Host verified {len(payloads)} firmware file(s).", flush=True)
            status["stage"] = "setup"
            save()
        version = sdk.setup(release, offline)
        status["kernel"] = version
        config = sdk.target_root(version) / "boot" / f"config-{version}"
        if config.exists():
            status["instrumentation"] = custom.features(config.read_text())
        status["kmemleak_requested"] = project.kmemleak
        if project.kmemleak and not status.get("instrumentation", {}).get("kmemleak"):
            raise RuntimeError("Selected kernel lacks CONFIG_DEBUG_KMEMLEAK. Run kernel-build first.")
        if project.wifi_lab or project.station:
            status["stage"] = "wifi-setup"
            save()
            wifi.check_kernel(version, physical=bool(project.station))
            wifi.setup(offline, wpa=project.wpa2)
        if project.wifi_lab:
            print(f"Simulating two Wi-Fi radios on Linux {version}", flush=True)
        else:
            status.update(stage="build")
            save()
            print(f"Building {project.name}.ko for Linux {version}", flush=True)
        env = custom.environment() if is_custom(version) else sdk.environment()
        with ExitStack() as stack:
            work = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=sdk.CACHE)))
            ko = None
            if not project.wifi_lab:
                ko = build(project, work, out, version, env)
                status["sha256"] = hashlib.sha256(ko.read_bytes()).hexdigest()
            if action in ("test", "wifi"):
                status["stage"] = "initramfs"
                save()
                if project.wpa2:
                    # Keep the key and its archive in private tmpfs, separate from the build and reports.
                    if subprocess.check_output(["stat", "-f", "-c", "%T", "/dev/shm"]).strip() != b"tmpfs":
                        raise RuntimeError("WPA2 requires tmpfs at /dev/shm.")
                    work = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/dev/shm")))
                order = initramfs(project, ko, work, version, env, payloads)
                if project.wpa2:
                    (work / "root/network-key").unlink()
                del payloads
                opts = project.usb
                if opts.identity:
                    status["usb"] = {"identity": opts.identity, "virtual": opts.virtual,
                                     "replug": opts.replug, "require_bound": opts.require_bound}
                status.update(stage="usb" if opts.identity else "boot", modules=order)
                save()
                print("Guest module load order: " + " -> ".join(order), flush=True)
                if opts.model:
                    sdk.enable_usb(env, offline, model=True)
                elif opts.identity and not opts.virtual:
                    sdk.enable_usb(env, offline)
                if project.prepare_only:
                    status.update(stage="image-ready", status="passed", image_bytes=(work / "initrd").stat().st_size)
                    save()
                    print(f"PASS prepare {project.name} {version}. No guest boot or USB access.", flush=True)
                    return
                debug = None
                if project.break_at or project.wait_gdb:
                    status["stage"] = "debugger"
                    save()
                    debug = debugger.Session(project, work, out, offline)

                def record(step):
                    status["usb"]["lifecycle"].append(step)
                    save()

                if opts.identity and not opts.virtual:
                    status["usb"]["lifecycle"] = []
                status["stage"] = "boot"
                save()
                events = boot(project, work, out, version, env, order, debug, record)
                if project.break_at:
                    status["breakpoint"] = project.break_at
                if opts.identity:
                    status["usb"]["events"] = events
    except (Exception, KeyboardInterrupt) as exc:
        status.update(status="failed", error=str(exc) or "Run interrupted.")
        save()
        raise
    status.update(status="passed", stage="done")
    save()
    print(f"PASS {action} {project.name} {version}", flush=True)


def run(action, project, output, releases, offline=False):
    output.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"{project.name}-", dir=output))
    print(f"Results: {out}", flush=True)
    if len(releases) == 1:
        run_one(action, project, out, releases[0], offline)
        return out

    # A failure on one kernel must not hide results for later releases.
    results = []
    report = {"action": action, "module": project.name, "status": "running",
              "requested": releases, "results": results}
    summary = out / "matrix.json"
    save_json(summary, report)
    for version in releases:
        folder = out / version
        try:
            run_one(action, project, folder, version, offline)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            print(f"FAIL {version}: {error}", flush=True)
            if not (folder / "status.json").exists():
                raise
        except KeyboardInterrupt:
            report["status"] = "interrupted"
            save_json(summary, report)
            raise
        results.append(json.loads((folder / "status.json").read_text()))
        save_json(summary, report)

    failed = [row for row in results if row["status"] != "passed"]
    report["status"] = "failed" if failed else "passed"
    save_json(summary, report)
    print(f"Matrix: {len(results) - len(failed)}/{len(results)} passed")
    for row in results:
        print(f"  {row['kernel']:26} {row['status']:8} {row['stage']}")
    report_html(out, report)
    print(f"Matrix report: {out / 'report.html'}", flush=True)
    if failed:
        raise RuntimeError("Matrix failed for " + ", ".join(row["kernel"] for row in failed))
    return out
