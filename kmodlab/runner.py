# SPDX-License-Identifier: GPL-2.0-only
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import sdk
from .project import load_order, validate_log


def build(project, work, out, version, env):
    src = work / "src"
    if sdk.CACHE.is_relative_to(project.source):
        raise ValueError("请将 module.source 指向独立的驱动源码目录")
    ignore = shutil.ignore_patterns(".git", "runs", "*.ko", "*.o", "*.mod", "*.mod.c",
                                    ".*.cmd", "Module.symvers", "modules.order", ".tmp_versions")
    shutil.copytree(project.source, src, ignore=ignore, symlinks=True)
    headers = sdk.SDK / "usr/src" / f"linux-headers-{version}"
    cmd = ["make", "-j4", "-C", headers, f"M={src}", "CC=x86_64-linux-gnu-gcc", "modules"]
    with (out / "build.log").open("wb") as f:
        result = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.STDOUT)
    if result.returncode:
        print((out / "build.log").read_text(errors="replace")[-3000:])
        result.check_returncode()
    ko = src / (project.name + ".ko")
    if not ko.is_file():
        raise RuntimeError(f"Kbuild 未生成 {ko.name}，请检查 module.name")
    info = subprocess.check_output(["modinfo", ko], text=True, env=env)
    (out / "modinfo.txt").write_text(info)
    fields = [s.partition(":") for s in info.splitlines()]
    meta = {k: v.strip() for k, _, v in fields}
    if meta.get("name") != project.module or not meta.get("vermagic", "").startswith(version + " "):
        raise RuntimeError("模块名称或目标内核 ABI 不匹配")
    if project.alias_prefix and not any(
            k == "alias" and v.strip().startswith(project.alias_prefix) for k, _, v in fields):
        raise RuntimeError(f"缺少 alias 前缀：{project.alias_prefix}")
    return Path(shutil.copyfile(ko, out / ko.name))


def write_lines(path, values):
    path.write_text("".join(x + "\n" for x in values))


def initramfs(project, ko, work, version, env):
    root = work / "root"
    for sub in ("bin", "proc", "sys", "dev", "lib/firmware"):
        (root / sub).mkdir(parents=True)
    (root / "init").write_text(Path(__file__).with_name("init.sh").read_text())
    (root / "init").chmod(0o755)
    shutil.copy(sdk.SDK / "usr/bin/busybox", root / "bin")
    (root / "bin/sh").symlink_to("busybox")
    for f in (sdk.SDK / "lib/firmware").glob("regulatory.db*"):
        shutil.copy(f, root / "lib/firmware")
    modules = sdk.SDK / "usr/lib/modules" / version / "kernel"
    index = {p.name.removesuffix(".ko.zst").replace("-", "_"): p
             for p in modules.rglob("*.ko.zst")}

    def unpack(name):
        dest = root / (name + ".ko")
        if name == project.module:
            shutil.copyfile(ko, dest)
        elif name in index:
            with dest.open("wb") as f:
                subprocess.run(["zstd", "-dc", index[name]], env=env, stdout=f, check=True)
        else:
            raise RuntimeError(f"找不到内核依赖 {name}，目前只支持发行版内置的依赖包")
        deps = subprocess.check_output(["modinfo", "-F", "depends", dest], env=env, text=True)
        return [d for d in deps.strip().split(",") if d]

    order = load_order(project.module, unpack)
    write_lines(root / "load-order", order)
    write_lines(root / "checks", project.sysfs)
    write_lines(root / "interface", [project.interface] if project.interface else [])
    files = [".", *(str(f.relative_to(root)) for f in sorted(root.rglob("*")))]
    with (work / "initrd").open("wb") as archive:
        subprocess.run(["cpio", "--quiet", "-o", "-H", "newc"], cwd=root, env=env,
                       input=("\n".join(files) + "\n").encode(), stdout=archive, check=True)
    return order


def boot(project, work, out, version, env, order):
    cmd = ["qemu-system-x86_64", "-accel", "tcg", "-cpu", "max", "-m", "768", "-smp", "2",
           "-nodefaults", "-no-reboot", "-display", "none", "-nic", "none", "-monitor", "none",
           "-serial", "stdio", "-L", sdk.SDK / "usr/share/qemu",
           "-bios", sdk.SDK / "usr/share/seabios/bios-256k.bin",
           "-kernel", sdk.SDK / "boot" / f"vmlinuz-{version}", "-initrd", work / "initrd",
           "-append", "console=ttyS0 panic=1 oops=panic"]
    log = out / "serial.log"
    with log.open("wb") as serial:
        subprocess.run(cmd, env=env, stdout=serial, stderr=subprocess.STDOUT,
                       timeout=project.timeout, check=True)
    text = log.read_text(errors="replace")
    for line in text.splitlines():
        if line.startswith("KML_"):
            print(line)
    validate_log(text, version, project, order)


def run(action, project, output):
    output.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"{project.name}-", dir=output))
    print(f"结果目录 {out}", flush=True)
    status = {"action": action, "module": project.name, "status": "running", "stage": "setup"}

    def save():
        tmp = out / "status.tmp"
        tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, out / "status.json")

    save()
    try:
        version = sdk.setup()
        status.update(kernel=version, stage="build")
        save()
        print(f"编译 {project.name}.ko · Linux {version}", flush=True)
        env = sdk.environment()
        with tempfile.TemporaryDirectory(dir=sdk.CACHE) as tmp:
            work = Path(tmp)
            ko = build(project, work, out, version, env)
            status["sha256"] = hashlib.sha256(ko.read_bytes()).hexdigest()
            if action == "test":
                status["stage"] = "initramfs"
                save()
                order = initramfs(project, ko, work, version, env)
                status.update(stage="boot", modules=order)
                save()
                print("QEMU 加载顺序 " + " → ".join(order), flush=True)
                boot(project, work, out, version, env, order)
    except (Exception, KeyboardInterrupt) as exc:
        status.update(status="failed", error=str(exc) or "操作被中断")
        save()
        raise
    status.update(status="passed", stage="done")
    save()
    print(f"PASS {action} {project.name} {version}")
    return out
