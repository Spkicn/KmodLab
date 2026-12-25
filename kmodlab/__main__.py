# SPDX-License-Identifier: GPL-2.0-only
import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import __version__, sdk
from .project import config_path, parse
from .runner import run

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(
        description="Build out-of-tree Linux kernel modules and test them in a disposable QEMU guest."
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="action", required=True)
    for cmd, desc in [
        ("doctor", "Check the host environment and cached SDK."),
        ("setup", "Prepare the compiler, target kernel and QEMU."),
        ("build", "Build the module and verify its metadata."),
        ("test", "Build the module, load it in QEMU and run the configured checks."),
    ]:
        child = sub.add_parser(cmd, help=desc, description=desc)
        if cmd in ("build", "test"):
            child.add_argument(
                "config", nargs="?", default=str(ROOT / "examples/vnet/kmodlab.toml"),
                help="Path to a TOML configuration file (default: examples/vnet/kmodlab.toml).",
            )
    args = parser.parse_args()
    if args.action == "doctor":
        sdk.preflight()
        print("Host prerequisites met.")
        print("SDK directory:", sdk.SDK)
        if os.getuid() == 0:
            print("Running as root. Only build code you trust.")
        if sdk.SDK.exists():
            print("Target kernel:", sdk.verify())
        else:
            print("The first build or test will prepare the SDK.")
    elif args.action == "setup":
        print("SDK ready for Linux", sdk.setup())
    else:
        run(args.action, parse(config_path(args.config)), ROOT / "runs")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("FAIL", error, file=sys.stderr)
        sys.exit(1)
