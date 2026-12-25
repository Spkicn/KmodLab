# SPDX-License-Identifier: GPL-2.0-only
import argparse
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__, scaffold, sdk, usb
from .project import config_path, parse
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
    inventory = command("usb", "List USB devices visible in Windows and Linux without attaching them.")
    inventory.add_argument("--json", action="store_true", help="Print machine-readable inventory.")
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
            child.add_argument("--usb", action="store_true", help="Prepare the QEMU libusb backend.")
        if cmd == "test":
            group = child.add_mutually_exclusive_group()
            group.add_argument("--usb", metavar="VID:PID", help="Pass one matching Linux USB device to QEMU.")
            group.add_argument("--usb-tablet", action="store_true", help="Use QEMU's virtual USB tablet.")
            child.add_argument("--windows-bus", metavar="BUSID", help="Temporarily attach a shared Windows device.")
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
    elif args.action == "usb":
        usb.inventory(args.json)
    elif args.action == "kernels":
        sdk.list_kernels(args.available)
    elif args.action == "use":
        sdk.use(args.release)
        print("Default kernel:", args.release)
    elif args.action == "init":
        path = scaffold.create(config_path(args.directory, base), args.template, args.name)
        print(f"Created {args.template} project: {path.parent}")
        if "KMODLAB_CALLER" in os.environ:
            config = subprocess.check_output(["wslpath", "-w", path], text=True).strip()
            print(f'Run from the KmodLab root: .\\kmodlab.cmd test "{config}"')
        else:
            print(f'Run from the KmodLab root: python3 -m kmodlab test "{path}"')
    elif args.action == "setup":
        for release in targets(args.kernel, ()):
            print("SDK ready for Linux", sdk.setup(release, args.offline))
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
                               args.replug, args.require_bound, args.live)
            if opts.identity and not opts.tablet and (len(releases) != 1 or args.all_cached):
                raise ValueError("Select one kernel for physical USB tests. Use -k to override a matrix.")
            project = replace(project, usb=opts)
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
