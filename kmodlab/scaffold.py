# SPDX-License-Identifier: GPL-2.0-only
"""Create a small, self-contained Kbuild project in a new directory."""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATES = {
    "minimal": HERE / "templates/minimal.c",
    "usbnet": HERE.parent / "examples/usbnet/labeth.c",
    "vnet": HERE.parent / "examples/vnet/labnet.c",
    "usb": HERE / "templates/usb.c",
    "async": HERE.parent / "examples/async/labasync.c",
    "control": HERE.parent / "examples/control/labctrl.c",
    "protocol": HERE.parent / "examples/protocol/labproto.c",
}


def create(directory, template, name=None):
    if name is None:
        name = directory.name.replace("-", "_")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,54}", name):
        raise ValueError("Use --name with a C identifier of up to 55 characters.")
    if name.lower() in {"con", "nul", "prn", "aux"} or re.fullmatch(r"(com|lpt)[1-9]", name, re.I):
        raise ValueError("This name is reserved on Windows. Choose another --name.")
    config = f'[module]\nname = "{name}"\n\n[test]\ntimeout = 90\n'
    if template == "vnet":
        config += 'sysfs = ["/sys/class/net/lab0"]\ninterface = "lab0"\n'
    elif template == "usbnet":
        config += 'interface = "kml0"\n'
    elif template == "usb":
        config += f'sysfs = ["/sys/bus/usb/drivers/{name}"]\n'
    files = {
        f"{name}.c": TEMPLATES[template].read_text(),
        "Kbuild": f"# SPDX-License-Identifier: GPL-2.0-only\nobj-m := {name}.o\n",
        "kmodlab.toml": config,
        ".gitignore": "*.ko\n*.o\n*.mod\n*.mod.c\n.*.cmd\nModule.symvers\nmodules.order\n",
    }
    scenarios = {"async": ("device", "timeout", "mismatch"),
                 "usbnet": ("device", "loss", "corrupt"),
                 "control": ("device", "mismatch"), "protocol": ("device", "recovery", "mismatch")}
    for scenario in scenarios.get(template, ()):
        filename = scenario + ".toml"
        files[filename] = (TEMPLATES[template].parent / filename).read_text()
    try:
        directory.mkdir(parents=True)
    except FileExistsError:
        raise ValueError(f"Destination already exists: {directory}. Choose a new directory.") from None
    for filename, text in files.items():
        with (directory / filename).open("x") as stream:
            stream.write(text)
    return directory / "kmodlab.toml"
