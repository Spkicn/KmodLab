# SPDX-License-Identifier: GPL-2.0-only
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Project:
    source: Path
    name: str
    sysfs: tuple[str, ...] = ()
    interface: str = ""
    alias_prefix: str = ""
    timeout: int = 90

    @property
    def module(self):
        return self.name.replace("-", "_")


def parse(path):
    with path.open("rb") as f:
        doc = tomllib.load(f)
    mod = doc.get("module", {})
    test = doc.get("test", {})
    if not isinstance(mod, dict) or not isinstance(test, dict):
        raise ValueError("module、test 必须是 TOML 表")
    unknown = ((doc.keys() - {"module", "test"}) | (mod.keys() - {"name", "source"})
               | (test.keys() - {"interface", "sysfs", "timeout", "alias_prefix"}))
    if unknown:
        raise ValueError(f"未知配置项：{sorted(unknown)}")
    name = mod.get("name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", name):
        raise ValueError("请填写 module.name（不含 .ko）")
    src = mod.get("source", ".")
    if not isinstance(src, str) or not src:
        raise ValueError("module.source 必须是目录路径")
    source = config_path(src, path.parent)
    if not any((source / f).is_file() for f in ("Kbuild", "Makefile")):
        raise ValueError(f"{source} 缺少 Kbuild 或 Makefile")
    checks = test.get("sysfs", [])
    if not isinstance(checks, list) or not all(
        isinstance(s, str) and re.fullmatch(r"/sys/[\w:./+-]+", s) and ".." not in Path(s).parts
        for s in checks
    ):
        raise ValueError("test.sysfs 必须是 /sys/ 下的路径列表")
    iface = test.get("interface", "")
    if not isinstance(iface, str) or not re.fullmatch(r"[\w.-]{0,15}", iface, re.ASCII):
        raise ValueError("test.interface 格式不正确")
    alias = test.get("alias_prefix", "")
    if not isinstance(alias, str):
        raise ValueError("test.alias_prefix 必须是字符串")
    timeout = test.get("timeout", 90)
    if type(timeout) is not int or not 1 <= timeout <= 600:
        raise ValueError("test.timeout 必须是 1–600 秒的整数")
    return Project(source, name, tuple(checks), iface, alias, timeout)


def config_path(value, base=Path(".")):
    if re.match(r"^[A-Za-z]:[\\/]", value):
        value = subprocess.check_output(["wslpath", "-u", value], text=True).strip()
    return (base / value.replace("\\", "/")).resolve()


def load_order(target, dependencies):
    """按硬依赖拓扑排序。modinfo 已排除编入内核的依赖。"""
    done, visiting, ordered = set(), set(), []

    def visit(name):
        name = name.replace("-", "_")
        if name in done:
            return
        if name in visiting:
            raise ValueError(f"模块循环依赖：{name}")
        visiting.add(name)
        for child in dependencies(name):
            visit(child)
        visiting.remove(name)
        done.add(name)
        ordered.append(name)

    visit(target)
    return ordered


def validate_log(log, version, project, modules):
    markers = [f"KML_KERNEL {version}", *(f"KML_LOADED {m}" for m in modules),
               *(f"KML_EXISTS {p}" for p in project.sysfs)]
    if project.interface:
        markers.append("KML_LINK_CYCLE " + project.interface)
    markers.append("KML_CHECKS_DONE")
    fault = re.search(r"KML_FAIL[^\n]*|Kernel panic|BUG:|Oops:|WARNING: CPU:", log)
    if fault:
        raise RuntimeError(f"客体异常：{fault[0]}")
    lines = iter(log.splitlines())
    for marker in markers:
        if marker not in lines:
            raise RuntimeError(f"缺少测试标记：{marker}")
