#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only host inventory -> reviewed per-VM SeaBIOS deployment bundle.

Generation and verification never change PCI configuration, VM configuration,
driver bindings, or ACS. Only generation/sealing writes bundle files. Optional
qm showcmd inspection can activate VM storage; use it only during maintenance.
"""
import argparse
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys

PCI = Path("/sys/bus/pci/devices")
CONF = Path("/etc/gpu-p2p.conf")
HERE = Path(__file__).resolve().parent
MIB = 1 << 20
GIB = 1 << 30
U64 = 1 << 64
MEM = 0x200
TYPE = 0x1f00
PREF64 = 0x102000
BAD = 0x30000000
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")
VMID = re.compile(r"[1-9][0-9]{2,8}")
FILES = ("profile.json", "p2p-profile.h", "qemu-args.txt", "host-map.json",
         "guest-expected.json", "verify-identity.args", "ownership.conf", "SHA256SUMS")


class Refuse(ValueError):
    pass


def require(ok, msg):
    if not ok:
        raise Refuse(msg)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, f"missing companion {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def companions():
    guard = HERE / "gpu-p2p-vm-guard.py"
    if not guard.exists():
        guard = HERE.parent / "hooks" / "vm-guard.py"
    return load("p2p_guard", guard), load("p2p_profile", HERE / "compile-rom-profile.py")


def canonical_gpus(text):
    gpus = text.split(",")
    require(2 <= len(gpus) <= 8 and all(BDF.fullmatch(x) for x in gpus)
            and len(set(gpus)) == len(gpus), "expected 2-8 distinct full lowercase GPU BDFs")
    require(len({b.split(".")[0] for b in gpus}) == len(gpus),
            "one GPU function per physical PCI slot required")
    return set(gpus)


def power2(v):
    return v > 0 and v & (v - 1) == 0


def align_up(v, a):
    return (v + a - 1) // a * a


def align_down(v, a):
    return v // a * a


def number(value):
    require(isinstance(value, str) and re.fullmatch(r"(?:0x[0-9a-fA-F]{1,16}|[0-9]+)", value),
            f"invalid integer {value!r}")
    v = int(value, 16 if value.startswith("0x") else 10)
    require(0 <= v < U64, "integer outside uint64")
    return v


def size_arg(value):
    m = re.fullmatch(r"([1-9][0-9]*)([KMGTP]?)", value)
    require(m is not None, f"invalid binary size {value!r}")
    v = int(m[1]) << (10 * ("KMGTP".index(m[2]) + 1) if m[2] else 0)
    require(0 < v < U64, "size outside uint64")
    return v


def number_or_size(value):
    return 0 if value == "0" else size_arg(value)


def paths(vmid, rom=None, log=None):
    rom = rom or f"/var/lib/vz/template/qemu/seabios-p2p-{vmid}.bin"
    log = log or f"/var/log/proxmox-gpu-p2p/vm-{vmid}.log"
    for value, suffix in ((rom, f"-{vmid}.bin"), (log, f"-{vmid}.log")):
        require(re.fullmatch(r"/[A-Za-z0-9_./-]+", value) and
                str(Path(value)) == value and ".." not in Path(value).parts
                and Path(value).name.endswith(suffix),
                f"path must be canonical absolute and end in {suffix}: {value}")
    return rom, log


def resources(path):
    lines = (path / "resource").read_text().splitlines()
    require(len(lines) >= 6, f"{path.name}: incomplete PCI BAR inventory")
    result = []
    for idx, line in enumerate(lines[:6]):
        fields = line.split()
        require(len(fields) == 3 and all(re.fullmatch(r"0x[0-9a-fA-F]{1,16}", f)
                                         for f in fields),
                f"{path.name}: malformed BAR{idx}")
        lo, hi, flags = map(lambda v: int(v, 16), fields)
        require(hi >= lo, f"{path.name}: reversed BAR{idx}")
        result.append([lo, hi, flags])
    return result


def fixed_bar(bars, idx, bdf):
    lo, hi, flags = bars[idx]
    require(lo > 0 and flags & TYPE == MEM and flags & PREF64 == PREF64 and not flags & BAD,
            f"{bdf}: BAR{idx} must be assigned enabled 64-bit prefetchable memory")
    size = hi - lo + 1
    require(power2(size) and size >= 4096 and lo % size == 0 and hi < U64 - 1,
            f"{bdf}: BAR{idx} size/address invalid")
    require(idx < 5 and bars[idx + 1] == [0, 0, 0],
            f"{bdf}: upper half of BAR{idx} is not empty")
    return lo, size


def hexfile(path, digits):
    value = path.read_text().strip()
    require(re.fullmatch(r"0x[0-9a-fA-F]{" + str(digits) + "}", value),
            f"{path}: invalid PCI identity")
    return int(value, 16)


def read_gpu(pci, bdf, db_bar, pattern):
    require(BDF.fullmatch(bdf) and db_bar in (2, 3, 4), "invalid GPU BDF or doorbell BAR")
    d = pci / bdf
    physical = d.resolve(strict=True)
    require(physical.name == bdf and physical.is_dir(), f"{bdf}: invalid PCI path")
    vendor, device, cls = (hexfile(d / k, n) for k, n in
                           (("vendor", 4), ("device", 4), ("class", 6)))
    require(vendor == 0x1002 and 0 < device < 0xffff and cls >> 16 in (3, 0x12)
            and pattern.fullmatch(f"{vendor:04x}:{device:04x}"),
            f"{bdf}: GPU identity/class differs from configuration")
    subvendor = hexfile(d / "subsystem_vendor", 4)
    subdevice = hexfile(d / "subsystem_device", 4)
    require(0 < subvendor < 0xffff and 0 <= subdevice < 0xffff,
            f"{bdf}: invalid subsystem identity for guest manifest")
    require(not (d / "physfn").is_symlink() and not (d / "physfn").exists()
            and not list(d.glob("virtfn*")), f"{bdf}: SR-IOV function or active VFs")
    if (d / "sriov_numvfs").exists():
        require((d / "sriov_numvfs").read_text().strip() == "0", f"{bdf}: active VFs")
    bars = resources(d)
    base, length = fixed_bar(bars, 0, bdf)
    db, db_size = fixed_bar(bars, db_bar, bdf)
    require(base >= 4 * GIB, f"{bdf}: BAR0 below 4 GiB")
    # The enabled firmware accepts only these two prefetchable resources
    # in a GPU subtree; other non-prefetch BARs are handled by SeaBIOS.
    occupied = {0, 1, db_bar, db_bar + 1}
    for i, (lo, hi, flags) in enumerate(bars):
        if i in occupied:
            continue
        require(not (flags & 0x2000), f"{bdf}: unexpected additional prefetch BAR{i}")
        require((not flags and lo == hi == 0) or (flags and lo > 0 and not flags & BAD),
                f"{bdf}: unassigned/disabled BAR{i}")
    group = (d / "iommu_group").resolve(strict=True)
    members = sorted(p.name for p in (group / "devices").iterdir())
    require(bdf in members and all(BDF.fullmatch(x) for x in members),
            f"{bdf}: invalid IOMMU group")
    chain = [p.name for p in physical.parents if BDF.fullmatch(p.name)]
    require(chain, f"{bdf}: no upstream PCI bridge")
    for b in chain:
        bp = (pci / b).resolve(strict=True)
        require(bp in physical.parents and hexfile(bp / "class", 6) >> 8 == 0x0604,
                f"{bdf}: invalid upstream bridge {b}")
    try:
        drv = Path(os.readlink(d / "driver")).name
    except FileNotFoundError:
        drv = "unbound"
    require(drv in ("vfio-pci", "unbound"), f"{bdf}: host driver {drv}; stop workloads first")
    require(not (d / "boot_vga").exists() or (d / "boot_vga").read_text().strip() == "0",
            f"{bdf}: boot VGA")
    return {"bdf": bdf, "path": str(physical), "vendor": vendor, "device": device,
            "class": cls >> 8, "subsystem_vendor": subvendor,
            "subsystem_device": subdevice,
            "bars": bars, "bar0": base, "size0": length, "host_doorbell": db,
            "db_size": db_size, "chain": chain, "group": members}


def inventory(data, vmid, selected, db_bar, pci, guard, assertion=None):
    owners, slots, pattern = guard.validate_config(data)
    require(VMID.fullmatch(vmid) and selected == {b for b, v in owners.items() if v == vmid},
            "selected GPUs must equal the complete registered owner set")
    require(2 <= len(selected) <= 8 and len({b.split(".")[0] for b in selected}) == len(selected),
            "deployment requires 2..8 GPU functions on distinct physical PCI slots")
    guard.check_separate_chains(pci, owners)
    entries = [read_gpu(pci, b, db_bar, pattern) for b in sorted(selected)]
    common = set(entries[0]["chain"]).intersection(*(set(e["chain"]) for e in entries[1:]))
    require(common, "selected GPUs do not share an upstream bridge")
    own_slots = {b.split(".")[0] for b in selected}
    for entry in entries:
        require(all(m in entry["chain"] or m.split(".")[0] in own_slots for m in entry["group"]),
                f"{entry['bdf']}: unrelated IOMMU group member")
        require(assertion is None or entry["db_size"] == assertion,
                f"{entry['bdf']}: doorbell size assertion mismatch")
    if data.get("BAR0_SIZE_STR"):
        expected_size = size_arg(data["BAR0_SIZE_STR"])
        require(all(e["size0"] == expected_size for e in entries),
                "BAR0 size differs from configured expectation")
    expected = data.get("BAR_RESCAN_EXPECTED_" + data["OWNER_" + vmid], "")
    if expected:
        want = {b: int(v, 16) for b, v in (s.split("=") for s in expected.split())}
        require(want == {e["bdf"]: e["bar0"] for e in entries},
                "host BAR0 differs from approved recovery map")
    intervals = sorted((lo, hi + 1, e["bdf"], i)
                       for e in entries for i, (lo, hi, flags) in enumerate(e["bars"])
                       if lo and flags & TYPE == MEM)
    require(all(a[1] <= b[0] for a, b in zip(intervals, intervals[1:])),
            "overlapping physical GPU memory BARs")
    return sorted(entries, key=lambda e: (e["bar0"], e["bdf"]))


def aperture(lo, hi, floor, limit):
    size = GIB
    while size < U64:
        start = align_down(lo, size)
        if start + size >= hi:
            return (start, size) if start >= floor and start + size <= limit else None
        size <<= 1
    return None


def solve(entries, db_bar, floor, limit, extra):
    """Enumerate the nearest aligned before/after placement per GPU.
    At most 2^8 candidates. Moving a doorbell further from its BAR cannot
    improve containment/nonoverlap. Optimize aperture size then window span.
    """
    require(2 <= len(entries) <= 8 and 4 * GIB <= floor < limit <= U64
            and 0 <= extra < U64, "invalid layout constraints")
    require(all(a["bar0"] + a["size0"] <= b["bar0"] for a, b in zip(entries, entries[1:])),
            "identity BARs overlap or are not sorted")
    choices = []
    for e in entries:
        b, s, d = e["bar0"], e["size0"], e["db_size"]
        require(power2(s) and power2(d) and b % s == 0 and b >= floor and b + s <= limit,
                f"{e['bdf']}: invalid identity BAR bounds")
        starts = [align_up(b + s, d)]
        if b >= d:
            starts.append(align_down(b - d, d))
        options = []
        for db in starts:
            lo = align_down(min(b, db), MIB)
            hi = align_up(max(b + s, db + d), MIB)
            if lo >= floor and hi <= limit and (db + d <= b or db >= b + s):
                options.append({"vendor": e["vendor"], "device": e["device"], "class": e["class"],
                                "db_bar": db_bar, "bar0": b, "size0": s,
                                "doorbell": db, "db_size": d, "lo": lo, "hi": hi})
        choices.append(options)
    best = None
    for candidate in itertools.product(*choices):
        if any(a["hi"] > b["lo"] for a, b in zip(candidate, candidate[1:])):
            continue
        start, end = candidate[0]["lo"], candidate[-1]["hi"]
        hole = aperture(start, end + extra, floor, limit)
        if hole is None:
            continue
        rank = (hole[1], end - start, sum(g["hi"] - g["lo"] for g in candidate),
                tuple(g["doorbell"] for g in candidate))
        if best is None or rank < best[0]:
            best = (rank, hole, candidate)
    require(best is not None, "no nonoverlapping aligned identity layout fits the reviewed aperture")
    _, (lo, size), candidate = best
    return {"version": 1, "hole_start": lo, "hole_size": size,
            "gpus": [dict(g, bus=i+2) for i, g in enumerate(candidate)]}


def qemu_args(entries, profile, rom, log, chassis, upstream=None):
    require(type(chassis) is int and 1 <= chassis <= 255 - len(entries) + 1,
            "downstream chassis range must be within 1..255")
    require(upstream is None or type(upstream) is int and 1 <= upstream <= 30,
            "upstream slot must be 1..30")
    args = ["-bios", rom, "-global", f"q35-pcihost.pci-hole64-size={profile['hole_size']:#x}",
            "-debugcon", "file:" + log, "-global", "isa-debugcon.iobase=0x402",
            "-device", "x3130-upstream,id=usw0,bus=pcie.0" +
            (f",addr={upstream:#x}" if upstream is not None else "")]
    for i, e in enumerate(entries):
        args += ["-device", f"xio3130-downstream,id=dsp{i},bus=usw0,chassis={chassis+i},addr={i:#x}"]
    for i, e in enumerate(entries):
        args += ["-device", f"vfio-pci,host={e['bdf']},bus=dsp{i},addr=0x0,rombar=0"]
    return args


def json_text(obj):
    return json.dumps(obj, sort_keys=True, indent=2) + "\n"


def digest(data):
    return hashlib.sha256(data.encode()).hexdigest()


def artifacts(meta, data, entries, compiler):
    # The pinned SeaBIOS limits high MMIO to 44 bits on guests below 1 TiB.
    # Conservatively cap all generated profiles to 44 bits even on larger guests.
    limit = 1 << min(meta["guest_phys_bits"], 44)
    profile = solve(entries, meta["db_bar"], meta["guest_reserved_end"],
                    limit, meta["extra_high_mmio"])
    header = compiler.render(profile)
    args = qemu_args(entries, profile, meta["rom"], meta["debug_log"],
                     meta["chassis_start"], meta["upstream_slot"])
    guest = [{"bdf": f"0000:{g['bus']:02x}:00.0", "host_bdf": e["bdf"],
              "subsystem_vendor": e["subsystem_vendor"],
              "subsystem_device": e["subsystem_device"], **g}
             for e, g in zip(entries, profile["gpus"])]
    guest_manifest = {"version": 2, "vmid": meta["vmid"],
                      "hole_start": profile["hole_start"], "hole_size": profile["hole_size"],
                      "upstream_slot": meta["upstream_slot"], "gpus": guest}
    host = {"version": 1, **meta, "owner": data["OWNER_" + meta["vmid"]], "devices": entries}
    ownership = {k: data[k] for k in ("GPUS", "GPU_REGEX", "P2P_VMIDS")}
    ownership.update({k: data[k] for k in sorted(data) if k.startswith(("SET_", "OWNER_"))})
    manifest_text = json_text(guest_manifest)
    result = {"profile.json": json_text(profile), "p2p-profile.h": header,
              "qemu-args.txt": shlex.join(args) + "\n", "host-map.json": json_text(host),
              "guest-expected.json": manifest_text,
              "verify-identity.args": f"--manifest guest-expected.json --sha256 {digest(manifest_text)}\n",
              "ownership.conf": "# Review-only ownership snapshot; do not install as configuration.\n" +
              "".join(f'{k}="{v}"\n' for k, v in ownership.items())}
    result["SHA256SUMS"] = "".join(f"{digest(result[k])}  {k}\n" for k in sorted(result))
    return result


def write_bundle(directory, files):
    # Exclusive creation prevents replacing any previously reviewed bundle.
    checked_directory(directory.parent)
    require(directory.is_absolute() and str(directory) == str(directory.parent / directory.name),
            "bundle output must be an absolute canonical path")
    directory.mkdir(mode=0o700)
    created = []
    try:
        for name, content in files.items():
            path = directory / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            created.append(path)
            with os.fdopen(fd, "w") as f:
                f.write(content)
    except BaseException:
        for p in created:
            p.unlink()
        directory.rmdir()
        raise


def safe_read(directory, name, guard):
    with os.fdopen(guard.secure_open(directory / name, os.O_RDONLY | os.O_NONBLOCK)) as f:
        return f.read()


def checked_directory(directory):
    st = directory.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
            f"{directory}: expected root-owned non-writable bundle directory")
    # A symlink or writable ancestor could redirect the checked files.
    require(directory.is_absolute() and directory.resolve(strict=True) == directory,
            "bundle must be an absolute canonical path without symlinks")
    for p in directory.parents:
        s = p.stat()
        require(s.st_uid == 0 and not s.st_mode & 0o022, f"{p}: unsafe bundle ancestor")


def verify_bundle(directory, data, vmid, pci, guard, compiler):
    checked_directory(directory)
    record = json.loads(safe_read(directory, "host-map.json", guard),
                        object_pairs_hook=compiler.no_duplicates)
    keys = {"version", "vmid", "guest_phys_bits", "guest_reserved_end", "extra_high_mmio",
            "db_bar", "chassis_start", "upstream_slot", "rom", "debug_log", "owner", "devices"}
    require(isinstance(record, dict) and set(record) == keys and type(record["version"]) is int and record["version"] == 1
            and record["vmid"] == vmid, "invalid or wrong-owner host map")
    meta = {k: v for k, v in record.items() if k not in ("version", "owner", "devices")}
    validate_meta(meta)
    selected = canonical_gpus(",".join(e["bdf"] for e in record["devices"]))
    entries = inventory(data, vmid, selected, meta["db_bar"], pci, guard)
    expected = artifacts(meta, data, entries, compiler)
    for name in FILES:
        require(safe_read(directory, name, guard) == expected[name],
                f"{name}: bundle changed or current host map/config differs; regenerate offline")
    return meta, shlex.split(expected["qemu-args.txt"])


def validate_meta(meta):
    require(isinstance(meta["vmid"], str) and VMID.fullmatch(meta["vmid"]), "invalid VMID")
    require(type(meta["guest_phys_bits"]) is int and 36 <= meta["guest_phys_bits"] <= 52,
            "guest physical address width must be 36..52 bits")
    for k in ("guest_reserved_end", "extra_high_mmio"):
        require(type(meta[k]) is int and 0 <= meta[k] < U64, f"invalid {k}")
    require(meta["guest_reserved_end"] >= 4 * GIB, "guest reserved end must be >=4 GiB")
    require(type(meta["db_bar"]) is int and meta["db_bar"] in (2, 3, 4), "invalid doorbell BAR")
    require(paths(meta["vmid"], meta["rom"], meta["debug_log"]) ==
            (meta["rom"], meta["debug_log"]), "invalid deployment paths")
    require(type(meta["chassis_start"]) is int, "invalid chassis start")
    require(meta["upstream_slot"] is None or type(meta["upstream_slot"]) is int,
            "invalid upstream slot")


def rom_digest(meta, guard):
    rom = Path(meta["rom"])
    checked_directory(rom.parent)
    with os.fdopen(guard.secure_open(rom, os.O_RDONLY | os.O_NONBLOCK), "rb") as f:
        require(os.fstat(f.fileno()).st_nlink == 1, "ROM must not be hard-linked")
        image = f.read(262145)
    require(len(image) == 262144, "expected 256 KiB SeaBIOS image")
    return hashlib.sha256(image).hexdigest() + "  " + rom.name + "\n"


def check_log(meta, guard):
    log = Path(meta["debug_log"])
    checked_directory(log.parent)
    try:
        fd = guard.secure_open(log, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    try:
        require(os.fstat(fd).st_nlink == 1, "debug log must not be hard-linked")
    finally:
        os.close(fd)


def vm_config_args(text, expected, meta=None):
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and (key in ("args", "machine", "bios", "memory") or re.fullmatch(r"hostpci\d+", key)):
            require(key not in fields, "duplicate VM configuration field")
            fields[key] = value.strip()
    require(fields.get("bios", "seabios") == "seabios" and
            re.fullmatch(r"(?:pc-)?q35(?:-[A-Za-z0-9_.-]+)?", fields.get("machine", "").split(",")[0]),
            "VM must use SeaBIOS and explicit Q35")
    require(not any(k.startswith("hostpci") for k in fields),
            "native hostpci not supported with generated identity topology")
    require(shlex.split(fields.get("args", "")) == expected,
            "VM raw args differ from reviewed deployment bundle")
    if meta is not None:
        memory = fields.get("memory", "")
        # PVE memory is MiB; require explicit memory and bound max hotplug RAM.
        numbers = {}
        for i, field in enumerate(memory.split(",")):
            key, sep, value = field.partition("=")
            if not sep and i == 0:
                key, value = "current", key
            require(key in ("current", "max") and re.fullmatch(r"[1-9][0-9]*", value),
                    "reviewed explicit PVE memory/current/max required")
            require(key not in numbers, "duplicate VM memory field")
            numbers[key] = int(value)
        require("current" in numbers and numbers.get("max", numbers["current"]) >= numbers["current"],
                "invalid VM memory/current/max")
        require(4 * GIB + max(numbers.values()) * MIB <= meta["guest_reserved_end"],
                "VM configured memory exceeds reviewed reserved-memory bound")


def verify_vm(vmid, expected, guard, meta=None, runner=None, effective=False):
    runner = runner or guard.run
    for tail in (["--current", "1"], []):
        vm_config_args(runner([guard.QM, "config", vmid, *tail]), expected, meta)
    if not effective:
        return
    # Explicit maintenance operation: PVE showcmd can activate storage volumes.
    argv = shlex.split(runner([guard.QM, "showcmd", vmid]))
    require(argv and argv[0].startswith("/"), "cannot parse effective QEMU command")
    def values(option):
        result = []
        for i, token in enumerate(argv):
            if token.startswith("--"):
                token = token[1:]
            if token == option:
                require(i+1 < len(argv), f"missing {option} argument")
                result.append(argv[i+1])
            elif token.startswith(option + "="):
                result.append(token.split("=", 1)[1])
        return result
    for option in ("-bios", "-debugcon"):
        require(values(option) == [expected[expected.index(option)+1]],
                f"effective QEMU {option} differs or is duplicated")
    for key in ("q35-pcihost.pci-hole64-size", "isa-debugcon.iobase"):
        want = [expected[i+1] for i, t in enumerate(expected[:-1]) if t == "-global"
                and expected[i+1].startswith(key + "=")]
        require([v for v in values("-global") if v.startswith(key + "=")] == want,
                f"effective QEMU global {key} differs or is duplicated")
    require(not any(v.startswith("q35-pcihost.pci-hole64-start=") for v in values("-global")),
            "read-only hole64-start override present")
    devices = values("-device")
    want = [expected[i+1] for i, t in enumerate(expected[:-1]) if t == "-device"]
    def device_driver(value):
        if value.startswith("{"):
            props = json.loads(value, object_pairs_hook=guard.unique_json)
            require(isinstance(props, dict) and isinstance(props.get("driver"), str),
                    "invalid effective QEMU device object")
            return props["driver"]
        return value.split(",")[0].removeprefix("driver=")
    managed = [v for v in devices if device_driver(v) in
               ("x3130-upstream", "xio3130-downstream", "vfio-pci")]
    require(managed == want, "effective QEMU switch/VFIO topology differs")
    require(guard.arg_refs(argv, live=True) == guard.arg_refs(expected),
            "effective QEMU PCI assignments differ")
    used = set()
    for v in devices:
        if v.startswith("{"):
            props = json.loads(v, object_pairs_hook=guard.unique_json)
            fields = [f"{k}={value}" for k, value in props.items()]
        else:
            fields = v.split(",")[1:]
        for field in fields:
            key, sep, value = field.partition("=")
            if key in ("chassis", "chassis_nr"):
                n = int(value, 16 if value.startswith("0x") else 10)
                require(n not in used, f"effective QEMU chassis collision: {n}")
                used.add(n)


def stopped(vmid, guard, runner=None):
    runner = runner or guard.run
    require(runner([guard.QM, "status", vmid]).strip() == "status: stopped",
            f"VM {vmid}: not confirmed stopped")
    require(not (guard.PID_DIR / (vmid + ".pid")).exists(), f"VM {vmid}: QEMU PID file exists")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vmid", required=True)
    p.add_argument("--gpus")
    p.add_argument("--db-bar", type=int)
    p.add_argument("--db-size", help="exact binary size assertion, never a fallback")
    p.add_argument("--guest-phys-bits", type=int)
    p.add_argument("--guest-reserved-end", type=number,
                   help="reviewed exclusive end of guest RAM/reserved memory, at least 4 GiB")
    p.add_argument("--extra-high-mmio", type=number_or_size,
                   help="minimum tail headroom for other high resources (default 1G)")
    p.add_argument("--chassis-start", type=int)
    p.add_argument("--upstream-slot", type=number)
    p.add_argument("--rom")
    p.add_argument("--debug-log")
    modes = p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--output-dir", type=Path)
    modes.add_argument("--verify-bundle", type=Path)
    modes.add_argument("--seal-rom", type=Path)
    p.add_argument("--check-vm", action="store_true", help="verify configured VM and sealed ROM")
    p.add_argument("--check-effective-command", action="store_true",
                   help="also inspect qm showcmd (may activate storage volumes; maintenance only)")
    args = p.parse_args(argv)
    require(os.geteuid() == 0, "root required to read reviewed host configuration")
    require(VMID.fullmatch(args.vmid), "invalid VMID")
    require(not args.check_effective_command or args.check_vm and args.verify_bundle is not None,
            "--check-effective-command requires --verify-bundle and --check-vm")
    guard, compiler = companions()
    with os.fdopen(guard.secure_open(CONF, os.O_RDONLY)) as f:
        data = guard.read_config(f.read())
    guard.require_no_rescan_failure()
    if args.output_dir is not None:
        require(not args.check_vm and args.gpus is not None and args.guest_phys_bits is not None
                and args.guest_reserved_end is not None, "generation requires GPUs, guest width and reserved end")
        stopped(args.vmid, guard)
        rom, log = paths(args.vmid, args.rom, args.debug_log)
        meta = {"vmid": args.vmid, "guest_phys_bits": args.guest_phys_bits,
                "guest_reserved_end": args.guest_reserved_end,
                "extra_high_mmio": args.extra_high_mmio if args.extra_high_mmio is not None else GIB,
                "db_bar": args.db_bar if args.db_bar is not None else 2,
                "chassis_start": args.chassis_start if args.chassis_start is not None else 41,
                "upstream_slot": args.upstream_slot, "rom": rom, "debug_log": log}
        validate_meta(meta)
        entries = inventory(data, args.vmid, canonical_gpus(args.gpus), meta["db_bar"], PCI, guard,
                            size_arg(args.db_size) if args.db_size is not None else None)
        files = artifacts(meta, data, entries, compiler)
        # A second read catches a change during generation; this is not a lifetime lock.
        require(entries == inventory(data, args.vmid, canonical_gpus(args.gpus), meta["db_bar"],
                                     PCI, guard), "PCI map changed during generation")
        stopped(args.vmid, guard)
        write_bundle(args.output_dir, files)
        print(f"Generated reviewed-input bundle for VM {args.vmid}: {args.output_dir}")
        print(files["qemu-args.txt"], end="")
        print("Review, build, seal, configure and verify before startup. No hardware was changed.")
    else:
        require(all(v is None for v in (args.gpus, args.db_bar, args.db_size, args.guest_phys_bits,
                                        args.guest_reserved_end, args.extra_high_mmio, args.chassis_start,
                                        args.upstream_slot, args.rom, args.debug_log)),
                "verification/sealing uses only the recorded bundle parameters")
        directory = args.verify_bundle or args.seal_rom
        meta, expected = verify_bundle(directory, data, args.vmid, PCI, guard, compiler)
        if args.seal_rom is not None:
            require(not args.check_vm, "seal and effective VM verification are separate operations")
            stopped(args.vmid, guard)
            sealed = rom_digest(meta, guard)
            fd = os.open(directory / "ROM.sha256", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(sealed)
            print("Recorded deployed ROM digest; this does not attest its source or qualification.")
        elif args.check_vm:
            require(safe_read(directory, "ROM.sha256", guard) == rom_digest(meta, guard),
                    "deployed ROM digest differs from sealed bundle")
            if args.check_effective_command:
                stopped(args.vmid, guard)
            check_log(meta, guard)
            verify_vm(args.vmid, expected, guard, meta, effective=args.check_effective_command)
        print(f"Bundle verification PASS for VM {args.vmid}")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"gen-vm-args: REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
