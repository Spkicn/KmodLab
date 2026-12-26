# SPDX-License-Identifier: GPL-2.0-only
import argparse
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path, PureWindowsPath

from . import __version__, custom, debugger, diagnostics, model, parameters, scaffold, sdk, station, suite, usb, wifi
from .project import Project, config_path, parse, validate_device
from .releases import targets
from .runner import run

ROOT = Path(__file__).resolve().parent.parent


def arguments():
    parser = argparse.ArgumentParser(
        description="Build out-of-tree Linux kernel modules and test them in disposable QEMU guests."
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="action", required=True)

    def command(name, desc):
        return sub.add_parser(name, help=desc, description=desc)

    command("doctor", "Check the host environment and cached SDK.")
    def transfer_options(child):
        child.add_argument("--bidirectional", action="store_true", help="Measure download then upload, 1 MiB each.")
        child.add_argument("--min-upload-mbps", type=float, help="Require this upload rate with --bidirectional.")
        child.add_argument("--throughput", action="store_true", help="Time a verified 1 MiB TCP download.")
        child.add_argument("--min-mbps", type=float, help="Fail below this download rate with --throughput.")

    lab = command("wifi", "Run isolated Wi-Fi scan, association, DHCP and ping on two simulated radios.")
    transfer_options(lab)
    lab.add_argument("--wpa2", action="store_true", help="Require WPA2-Personal with CCMP in the isolated lab.")
    lab.add_argument("-k", "--kernel", action="append", help="Select a guest kernel. Repeat for a matrix.")
    lab.add_argument("--fault", choices=["no-dhcp", "short-download", "bad-upload"], default="",
                     help="Inject a guest failure and expect a nonzero exit.")
    lab.add_argument("--offline", action="store_true", help="Use only cached tools and kernels.")
    batch = command("suite", "Test virtual scenarios across one or more kernels.")
    batch.add_argument("path", help="Path to the suite TOML file.")
    selection = batch.add_mutually_exclusive_group()
    selection.add_argument("-k", "--kernel", action="append", help="Select a kernel. Repeat for a matrix.")
    selection.add_argument("--all-cached", action="store_true", help="Use every cached kernel offline.")
    batch.add_argument("--offline", action="store_true", help="Only use cached tools and kernels.")
    batch.add_argument("--kmemleak", action="store_true", help="Require a guest leak scan in every case.")
    compare = command("compare", "Compare completed runs, kernel matrices or suites.")
    compare.add_argument("before", help="Baseline results directory.")
    compare.add_argument("after", help="Current results directory, receives comparison.json and comparison.html.")
    kernel = command("kernel-build", "Build a private Linux 7.0 debug kernel for QEMU.")
    kernel.add_argument("--name", default="debug", help="Cache name and kernel suffix (default: debug).")
    kernel.add_argument("--config", help="Kconfig fragment to apply to the guest profile.")
    kernel.add_argument("-j", "--jobs", default=8, type=int, help="Parallel compiler jobs (default: 8).")
    kernel.add_argument("--offline", action="store_true", help="Use cached sources and tools.")
    analyze = command("analyze", "Rebuild the diagnostics and HTML report for a local run.")
    analyze.add_argument("directory", help="Run directory containing status.json or matrix.json.")
    gdb = command("gdb", "Attach to the current --wait-gdb guest.")
    gdb.add_argument("--mi", action="store_true", help="Start the GDB machine interface.")
    validate = command("model", "Validate a virtual USB model without starting QEMU.")
    validate.add_argument("path", help="Path to a device TOML file.")
    inventory = command("usb", "List USB devices visible in Windows and Linux without attaching them.")
    inventory.add_argument("--json", action="store_true", help="Print machine-readable inventory.")
    inventory.add_argument("--check", metavar="VID:PID", help="Check one physical USB target without attaching it.")
    inventory.add_argument("--windows-bus", metavar="BUSID", help="Check this Windows bus with --check.")
    listing = command("kernels", "List cached kernel releases and the default selection.")
    listing.add_argument("--available", action="store_true", help="Include releases in local APT indexes.")
    use = command("use", "Choose a cached kernel as the default for this Linux user.")
    use.add_argument("release", help="Exact release from 'kernels'.")
    init = command("init", "Create a driver project in a new directory.")
    init.add_argument("directory", help="New project directory.")
    init.add_argument("--template", choices=scaffold.TEMPLATES, default="minimal", help="Default: minimal.")
    init.add_argument("--name", help="Module name. Defaults to the directory name with hyphens normalized.")
    for cmd, desc in [
        ("setup", "Prepare the compiler, target kernel and QEMU."),
        ("build", "Build the module and verify its metadata."),
        ("test", "Build the module, load it in QEMU and run the configured checks."),
    ]:
        child = command(cmd, desc)
        selection = child.add_mutually_exclusive_group()
        selection.add_argument("-k", "--kernel", action="append", metavar="RELEASE",
                               help="Select an exact release. Repeat to run multiple kernels.")
        child.add_argument("--offline", action="store_true", help="Use only cached tools and kernels.")
        if cmd == "setup":
            child.add_argument("--wpa2", action="store_true", help="Cache WPA2 guest tools.")
            child.add_argument("--wifi", action="store_true", help="Cache isolated Wi-Fi guest tools.")
            child.add_argument("--gdb", action="store_true", help="Prepare the private GDB tools.")
            child.add_argument("--model", action="store_true", help="Cache the QEMU usb-redir backend.")
            child.add_argument("--usb", action="store_true", help="Prepare the QEMU libusb backend.")
        if cmd == "test":
            transfer_options(child)
            child.add_argument("--prepare-only", action="store_true",
                               help="Build a USB station image without a password, guest boot or device access.")
            child.add_argument("--wifi-profile", metavar="FILE",
                               help="Use one local open or WPA2 test AP profile with a bound USB station.")
            child.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                               help="Override a target module parameter and verify sysfs. Repeat for distinct names.")
            child.add_argument("--firmware-dir", metavar="DIR",
                               help="Inject only local files pinned in [firmware], checking SHA-256 twice.")
            debug = child.add_mutually_exclusive_group()
            debug.add_argument("--break-at", metavar="FUNCTION", help="Stop once at a module function and record a backtrace.")
            debug.add_argument("--wait-gdb", action="store_true", help="Pause after loading the module for a debugger.")
            child.add_argument("--usb-trace", action="store_true", help="Record USB transfer metadata in the guest.")
            group = child.add_mutually_exclusive_group()
            group.add_argument("--usb", metavar="VID:PID", help="Pass one matching Linux USB device to QEMU.")
            group.add_argument("--model", metavar="FILE", help="Run a virtual USB scenario and require binding.")
            group.add_argument("--usb-tablet", action="store_true", help="Use QEMU's virtual USB tablet.")
            child.add_argument("--windows-bus", metavar="BUSID", help="Temporarily attach a shared Windows device.")
            child.add_argument("--kmemleak", action="store_true", help="Scan a supported guest for memory leaks.")
            child.add_argument("--cycles", type=int, help="Run 1 to 32 async USB load and unload cycles.")
            child.add_argument("--replug", action="store_true", help="Unplug and reconnect once in the guest.")
            child.add_argument("--require-bound", action="store_true", help="Require a USB interface bound to the module.")
            child.add_argument("--live", action="store_true", help="Stream the guest serial log.")
        if cmd in ("build", "test"):
            selection.add_argument("--all-cached", action="store_true",
                                   help="Run on every cached kernel without downloading packages.")
            child.add_argument(
                "config", nargs="?", default=str(ROOT / "examples/vnet/kmodlab.toml"),
                help="Path to a TOML configuration file (default: examples/vnet/kmodlab.toml).",
            )
    return parser.parse_args()


def main():
    args = arguments()
    base = Path(os.environ.get("KMODLAB_CALLER", "."))
    if args.action == "doctor":
        sdk.preflight()
        print("Host prerequisites met.")
        print("SDK directory:", sdk.SDK)
        if os.getuid() == 0:
            print("Running as root. Only build code you trust.")
        if sdk.SDK.exists():
            print("Target kernel:", sdk.setup(offline=True))
            print("Cached kernels:", len(sdk.cached_releases()))
        else:
            print("The first build or test will prepare the SDK.")
    elif args.action == "wifi":
        lab = Project(ROOT, wifi.MODULE, timeout=120, wifi_lab=True, wifi_fault=args.fault,
                      throughput=args.throughput or args.bidirectional, min_mbps=args.min_mbps,
                      wpa2=args.wpa2, bidirectional=args.bidirectional, min_upload_mbps=args.min_upload_mbps)
        station.check(lab, lab.usb)
        run("wifi", lab, ROOT / "runs", targets(args.kernel, ()), args.offline)
    elif args.action == "suite":
        suite.execute(config_path(args.path, base), ROOT / "runs", args.kernel,
                      args.all_cached, args.offline, args.kmemleak)
    elif args.action == "compare":
        suite.compare(config_path(args.before, base), config_path(args.after, base))
    elif args.action == "kernel-build":
        custom.build(args.name, args.jobs, config_path(args.config, base) if args.config else None, args.offline)
    elif args.action == "analyze":
        diagnostics.regenerate(config_path(args.directory, base))
    elif args.action == "gdb":
        debugger.client(args.mi)
    elif args.action == "model":
        spec = model.load(config_path(args.path, base))

        def count(items, noun):
            return f"{len(items)} {noun}{'' if len(items) == 1 else 's'}"

        mode = count(spec.steps, "step")
        if spec.batch:
            print(f"{spec.name} ({spec.identity}): {spec.batch.width} concurrent bulk requests, "
                  f"timeout retry={bool(spec.batch.timeout)}, disconnect with pending IN")
            return
        if spec.network:
            print(f"{spec.name} ({spec.identity}): Ethernet, {count(spec.network.plan, 'frame')}, "
                  f"{spec.network.size} bytes, MTU {spec.network.mtu}")
            return
        if spec.initial:
            mode = f"{count(spec.steps, 'rule')}, {spec.initial} -> {spec.final}"
        print(f"{spec.name} ({spec.identity}): {count(spec.endpoints, 'endpoint')}, {mode}, "
              f"{count(spec.registers, 'register')}")
    elif args.action == "usb":
        if args.check is not None:
            if not args.check:
                raise ValueError("Supply a USB identifier in VID:PID format.")
            if not usb.preflight(usb.Options(args.check, args.windows_bus or ""), args.json):
                sys.exit(1)
        elif args.windows_bus is not None:
            raise ValueError("--windows-bus requires --check VID:PID.")
        else:
            usb.inventory(args.json)
    elif args.action == "kernels":
        sdk.list_kernels(args.available)
    elif args.action == "use":
        sdk.use(args.release)
        print("Default kernel:", args.release)
    elif args.action == "init":
        path = scaffold.create(config_path(args.directory, base), args.template, args.name)
        print(f"Created {args.template} project: {path.parent}")
        suffix = f' --model "{path.parent / "device.toml"}"' if args.template in ("protocol", "control", "usbnet", "async") else ""
        if "KMODLAB_CALLER" in os.environ:
            config = subprocess.check_output(["wslpath", "-w", path], text=True).strip()
            if suffix:
                suffix = f' --model "{PureWindowsPath(config).with_name("device.toml")}"'
            print(f'Run from the KmodLab root: .\\kmodlab.cmd test "{config}"{suffix}')
        else:
            print(f'Run from the KmodLab root: python3 -m kmodlab test "{path}"{suffix}')
    elif args.action == "setup":
        for release in targets(args.kernel, ()):
            version = sdk.setup(release, args.offline)
            print("SDK ready for Linux", version)
            if args.wifi:
                wifi.check_kernel(version)
        if args.wpa2:
            wifi.setup(args.offline, wpa=True)
            print("WPA2 guest tools ready.")
        if args.wifi:
            wifi.setup(args.offline)
            print("Wi-Fi guest tools ready.")
        if args.gdb:
            tools, env = sdk.debugger(args.offline)
            subprocess.run(tools + ["-batch", "-ex", "show version"], env=env, check=True)
        if args.model:
            sdk.enable_usb(sdk.environment(), args.offline, model=True)
            print("QEMU USB model backend ready.")
        if args.usb:
            sdk.enable_usb(sdk.environment(), args.offline)
            print("QEMU USB host backend ready.")
    else:
        project = parse(config_path(args.config, base))
        if args.all_cached:
            sdk.preflight()
            releases = sdk.cached_releases()
            if not releases:
                raise RuntimeError("No cached kernels. Run 'setup' first.")
        else:
            releases = targets(args.kernel, project.releases)
        if args.action == "test":
            opts = usb.Options(args.usb or "", args.windows_bus or "", args.usb_tablet,
                               args.replug, args.require_bound, args.live,
                               model.load(config_path(args.model, base)) if args.model else None, args.cycles)
            if opts.identity and not opts.virtual and (len(releases) != 1 or args.all_cached):
                raise ValueError("Select one kernel for physical USB tests. Use -k to override a matrix.")
            if args.firmware_dir is not None:
                if not args.firmware_dir.strip():
                    raise ValueError("Supply a nonempty --firmware-dir path.")
                project = replace(project, firmware_dir=config_path(args.firmware_dir, base, resolve=False))
            profile = station.profile(config_path(args.wifi_profile, base)) if args.wifi_profile is not None else None
            project = replace(project, params=parameters.settings(dict(project.params), args.param),
                              station=profile, prepare_only=args.prepare_only,
                              throughput=args.throughput or args.bidirectional,
                              min_mbps=args.min_mbps, wpa2=bool(profile and profile.security == "wpa2"),
                              bidirectional=args.bidirectional, min_upload_mbps=args.min_upload_mbps)
            if args.prepare_only and (args.break_at or args.wait_gdb or args.live):
                raise ValueError("--prepare-only cannot start a debugger or live guest.")
            validate_device(project, opts)
            if project.firmware and project.firmware_dir is None:
                print("Firmware skipped. Supply --firmware-dir DIR to include the pinned files.")
            if opts.asynchronous:
                if opts.sessions > 1 and (args.break_at or args.wait_gdb):
                    raise ValueError("Use a single async cycle with GDB. Reloading changes module addresses.")
            debugger.validate(args.break_at, args.wait_gdb, len(releases))
            if args.usb_trace and not opts.identity:
                raise ValueError("--usb-trace requires --model, --usb-tablet or --usb VID:PID.")
            project = replace(project, usb=opts, break_at=args.break_at or "", wait_gdb=args.wait_gdb,
                              usb_trace=args.usb_trace, kmemleak=args.kmemleak)
        run(args.action, project, ROOT / "runs", releases, args.offline or args.all_cached)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.stdout.flush()
        print("FAIL", error, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Run interrupted.", file=sys.stderr)
        sys.exit(130)
