# SPDX-License-Identifier: GPL-2.0-only
"""Validate release names before using them as paths or package names."""
import re


def is_custom(value):
    return isinstance(value, str) and bool(re.fullmatch(r"7\.0\.[0-9]+-kml-[a-z][a-z0-9-]{0,19}", value))


def check_release(value):
    if is_custom(value):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"7\.0\.[0-9]+-[0-9]+-generic", value):
        raise ValueError(f"Expected an Ubuntu 7.0 release such as 7.0.0-48-generic, got {value!r}.")
    return value


def version_key(release):
    return tuple(map(int, re.findall(r"[0-9]+", release)))


def targets(cli, configured):
    """Explicit CLI targets replace the manifest matrix. Preserve the first occurrence."""
    values = cli or configured
    return list(dict.fromkeys(check_release(k) for k in values)) if values else [None]
