#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Compile a reviewed, host-specific JSON PCI identity profile into a C header.

This is the firmware profile interface. It never queries or modifies hardware.
A later host generator may emit this format; never invent missing BAR metadata.
"""
import argparse
import json
import re
from pathlib import Path
import sys

U64 = 1 << 64
MIB = 1 << 20
GIB = 1 << 30
FIELDS = {"bus", "vendor", "device", "class", "db_bar", "bar0", "size0",
          "doorbell", "db_size", "lo", "hi"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def integer(value, name, limit=U64):
    if isinstance(value, str):
        require(re.fullmatch(r"0x[0-9a-fA-F]{1,16}", value), f"{name}: expected hex string")
        try:
            value = int(value, 16)
        except ValueError as exc:
            raise ValueError(f"{name}: invalid hex integer") from exc
    require(type(value) is int and 0 <= value < limit, f"{name}: invalid unsigned integer")
    return value


def power2(value):
    return value > 0 and value & (value - 1) == 0


def within(lo, hi, addr, size):
    return lo <= addr < hi and 0 < size <= hi - addr


def parse(profile):
    require(isinstance(profile, dict) and set(profile) == {"version", "hole_start", "hole_size", "gpus"},
            "invalid profile fields")
    require(type(profile["version"]) is int and profile["version"] == 1, "unsupported profile version")
    lo = integer(profile["hole_start"], "hole_start")
    size = integer(profile["hole_size"], "hole_size")
    require(lo >= 4 * GIB and size >= GIB and power2(size) and lo % size == 0
            and lo + size < U64, "invalid aligned 64-bit aperture")
    gpus = profile["gpus"]
    require(isinstance(gpus, list) and 2 <= len(gpus) <= 8, "expected 2-8 GPU entries")
    result = []
    end = lo
    for i, gpu in enumerate(gpus):
        require(isinstance(gpu, dict) and set(gpu) == FIELDS, f"GPU {i}: invalid fields")
        g = {k: integer(v, f"GPU {i} {k}", 1 << 16 if k in ("vendor", "device", "class")
                        else 256 if k in ("bus", "db_bar") else U64) for k, v in gpu.items()}
        require(g["bus"] == i + 2 and g["db_bar"] in (2, 3, 4), f"GPU {i}: invalid bus/BAR")
        require(0 < g["vendor"] < 0xffff and 0 < g["device"] < 0xffff
                and g["class"] >> 8 in (0x03, 0x12), f"GPU {i}: invalid PCI identity")
        require(g["lo"] >= end and g["lo"] % MIB == g["hi"] % MIB == 0
                and within(lo, lo + size, g["lo"], g["hi"] - g["lo"]),
                f"GPU {i}: invalid/overlapping window")
        for bar, length in (("bar0", "size0"), ("doorbell", "db_size")):
            require(power2(g[length]) and g[length] >= 4096 and g[bar] % g[length] == 0
                    and within(g["lo"], g["hi"], g[bar], g[length]),
                    f"GPU {i}: invalid {bar} size/alignment/containment")
        require(g["bar0"] + g["size0"] <= g["doorbell"]
                or g["doorbell"] + g["db_size"] <= g["bar0"], f"GPU {i}: overlapping BARs")
        result.append(g)
        end = g["hi"]
    return lo, size, result


def render(profile):
    lo, size, gpus = parse(profile)
    lines = ["/* SPDX-License-Identifier: LGPL-3.0-only",
             " * Copyright (c) 2026 Faisal Biyari",
             " * Generated host-specific P2P firmware profile; do not edit. */",
             "#ifndef P2P_PROFILE_H", "#define P2P_PROFILE_H",
             "#define P2P_PROFILE_ENABLED 1",
             f"#define P2P_HOLE_START {lo:#x}ULL", f"#define P2P_HOLE_SIZE {size:#x}ULL",
             "static const struct p2p_gpu_spec p2p_gpus[] = {"]
    for g in gpus:
        values = [str(g["bus"]), f'{g["vendor"]:#x}', f'{g["device"]:#x}', f'{g["class"]:#x}',
                  str(g["db_bar"])]
        values += [f"{g[k]:#x}ULL" for k in ("bar0", "size0", "doorbell", "db_size", "lo", "hi")]
        lines.append("    { " + ", ".join(values) + " },")
    return "\n".join(lines + ["};", "#endif", ""])


def no_duplicates(items):
    result = {}
    for key, value in items:
        require(key not in result, f"duplicate JSON key {key}")
        result[key] = value
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("profile", type=Path)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    try:
        result = render(json.loads(args.profile.read_text(), object_pairs_hook=no_duplicates))
        args.output.write_text(result)
    except (ValueError, OSError) as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
