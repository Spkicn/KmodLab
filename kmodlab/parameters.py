# SPDX-License-Identifier: GPL-2.0-only
"""Canonical, readable module settings for reproducible guest runs."""
import re


def settings(table, overrides=()):
    if not isinstance(table, dict):
        raise ValueError("[parameters] must be a table of module settings.")
    values = dict(table)
    seen = set()
    for entry in overrides:
        key, sep, value = entry.partition("=")
        if not sep or key in seen:
            raise ValueError("Use --param NAME=VALUE once per name.")
        seen.add(key)
        values[key] = value
    if len(values) > 32:
        raise ValueError("Use at most 32 module parameters.")
    result = []
    for key, value in sorted(values.items()):
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,54}", key):
            raise ValueError("Use a module parameter name with letters, digits and underscores.")
        if type(value) is bool:
            value = "Y" if value else "N"
        elif type(value) is int:
            value = str(value)
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.,:+/-]{1,128}", value):
            raise ValueError(f"Invalid value for parameter {key}. Use a short, nonempty scalar.")
        result.append((key, value))
    if sum(len(k) + len(v) + 2 for k, v in result) > 2048:
        raise ValueError("Module parameter list exceeds 2048 bytes.")
    return tuple(result)


def check_names(params, info):
    declared = set(re.findall(r"^parm:[ \t]*([a-zA-Z0-9_]+):", info, re.MULTILINE))
    for name, _ in params:
        if name not in declared:
            raise ValueError(f"Unknown module parameter {name}. Check modinfo.txt.")
