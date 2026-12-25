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
    parser = argparse.ArgumentParser(description="KmodLab · Linux 树外模块构建和加载测试")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("doctor", help="检查基础环境和工具缓存")
    sub.add_parser("setup", help="准备编译器、目标内核和 QEMU")
    for cmd, desc in [("build", "仅编译并检查模块"), ("test", "编译并启动虚拟机测试")]:
        child = sub.add_parser(cmd, help=desc)
        child.add_argument("config", nargs="?", default=str(ROOT / "examples/vnet/kmodlab.toml"))
    args = parser.parse_args()
    if args.action == "doctor":
        sdk.preflight()
        print("基础环境可用。SDK 目录", sdk.SDK)
        if os.getuid() == 0:
            print("当前是 root 用户，请仅构建可信源码。")
        print("目标内核 " + sdk.verify() if sdk.SDK.exists() else "首次运行 test 会准备 SDK。")
    elif args.action == "setup":
        print("SDK 就绪", sdk.setup())
    else:
        run(args.action, parse(config_path(args.config)), ROOT / "runs")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("FAIL", error, file=sys.stderr)
        sys.exit(1)
