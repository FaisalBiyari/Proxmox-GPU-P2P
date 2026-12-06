#!/usr/bin/env python3
"""
gen-vm-args.py — generate a CONSISTENT set of:
  1. Validated host-specific JSON firmware profile (--profile-out)
  2. QEMU/PVE VM arguments (virtual switch + hole64 + ROM)
  3. Host preflight checklist
from live host sysfs. NEVER hand-copy hex constants — that is how campaigns die.

Run ON THE PROXMOX HOST as root. Example:
    python3 gen-vm-args.py --gpus <full-BDFs> --profile-out profile.json --rom /absolute/path/to/set-specific.bin

MIT licensed. Output is deterministic for given inputs.
"""
import argparse, importlib.util, json, os, re, sys
from pathlib import Path

SYS = "/sys/bus/pci/devices"
MIB = 0x100000

def read_resource(bdf, idx):
    path = f"{SYS}/{bdf}/resource"
    if not os.path.exists(path):
        sys.exit(f"FATAL: {path} missing (device absent?)")
    line = open(path).read().splitlines()[idx]
    lo, hi, flags = (int(x, 16) for x in line.split())
    if lo == 0 or hi < lo or flags & 0x30000000:
        return None
    return lo, hi, flags

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpus", required=True,
                    help="comma-separated host BDFs, will be sorted by BAR0")
    ap.add_argument("--db-bar", type=int, default=2,
                    help="doorbell BAR index to give an in-window slot (default 2)")
    ap.add_argument("--db-size", default=None,
                    help="optional exact size assertion, e.g. 4M; assigned sysfs BAR required")
    ap.add_argument("--vmid", type=int, help="also print 'qm set' command for this VMID")
    ap.add_argument("--rom", required=True, help="absolute, set-specific ROM deployment path")
    ap.add_argument("--profile-out", type=Path, required=True,
                    help="write validated JSON profile (new file; never overwrite)")
    a = ap.parse_args()

    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", a.rom):
        sys.exit("FATAL: ROM path must be absolute and contain no whitespace or shell metacharacters")
    gpus = sorted(g.strip() for g in a.gpus.split(",") if g.strip())
    if len(set(gpus)) != len(gpus) or any(not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]", g) for g in gpus):
        sys.exit("FATAL: expected distinct full lowercase GPU BDFs")
    if a.db_bar not in (2, 3, 4):
        sys.exit("FATAL: expected a 64-bit doorbell BAR at index 2, 3 or 4")
    n = len(gpus)
    if n < 2:
        sys.exit("FATAL: need >= 2 GPUs")
    if n > 8:
        sys.exit("FATAL: >8 GPUs untested")

    # Linux sysfs resource indexes BARs by their PCI BAR register slot.
    def parse_sz(s):
        s = s.strip().upper().rstrip("B")
        mult = {"K": 1024, "M": 1024**2, "G": 1024**3}.get(s[-1], 1)
        return int(float(s[:-1]) * mult) if s[-1] in "KMG" else int(s)
    ext_db = parse_sz(a.db_size) if a.db_size else None
    info = []
    for g in gpus:
        bar0 = read_resource(g, 0)
        db = read_resource(g, a.db_bar)
        if bar0 is None:
            sys.exit(f"FATAL: {g} BAR0 UNASSIGNED on host (firmware BAR quirk? "
                     f"see docs/30-vm-config.md rescan note)")
        if db is None:
            sys.exit(f"FATAL: {g} BAR{a.db_bar} unassigned; exact metadata required")
        for resource in (bar0, db):
            # Linux IORESOURCE_MEM | IORESOURCE_PREFETCH | IORESOURCE_MEM_64.
            if resource[2] & 0x102200 != 0x102200:
                sys.exit(f"FATAL: {g} profile requires 64-bit prefetchable memory BARs")
        db_sz = db[1] - db[0] + 1
        if ext_db is not None and ext_db != db_sz:
            sys.exit(f"FATAL: {g} doorbell size assertion does not match sysfs")
        dev = Path(SYS) / g
        vendor = int((dev / "vendor").read_text(), 16)
        device = int((dev / "device").read_text(), 16)
        cls = int((dev / "class").read_text(), 16) >> 8
        info.append({"bdf": g, "base": bar0[0], "sz": bar0[1] - bar0[0] + 1,
                     "db_sz": db_sz, "vendor": vendor, "device": device, "class": cls})
    info.sort(key=lambda d: d["base"])

    sz = {d["sz"] for d in info}
    if len(sz) != 1:
        sys.exit("FATAL: mixed BAR0 sizes not supported by generator")
    S = sz.pop()
    DB = max(d["db_sz"] for d in info if d["db_sz"]) if any(d["db_sz"] for d in info) else 0
    DB = (DB + MIB - 1) // MIB * MIB  # bridge windows are 1 MiB granular

    # --- window layout: [B_i, B_{i+1}) covers bar0_i (identity) + a doorbell slot ---
    B = [info[0]["base"]]
    db_addr, E = [], []
    for i, d in enumerate(info):
        b0 = d["base"]
        after_ok = (i == n - 1) or (info[i + 1]["base"] >= b0 + S + DB)
        if after_ok:
            db_addr.append(b0 + S)
            e = b0 + S + DB
        else:
            if B[i] + DB > b0:
                sys.exit(f"FATAL: cannot fit doorbell slot for GPU {d['bdf']} "
                         f"(no gap before/after its BAR0). Reduce GPUs per VM or "
                         f"share with 2 GPUs per VM.")
            db_addr.append(B[i])
            e = max(b0 + S, B[i] + DB)
        E.append(e)
        if i < n - 1:
            if e > info[i + 1]["base"]:
                sys.exit(f"FATAL: window overlap between {d['bdf']} and "
                         f"{info[i+1]['bdf']}")
            B.append(e)
    span_end = E[-1]
    span_start = B[0]
    # hole64: smallest power-of-two block, aligned on its own size, that
    # CONTAINS the whole span (align-down can expose a tail beyond a plain
    # roundup — Set-B class spans cross alignment boundaries).
    H = 1 << 30
    while True:
        aligned = span_start // H * H
        if aligned + H >= span_end:
            break
        H <<= 1
    span_start = aligned

    def hx(v): return f"0x{v:x}"

    profile = {"version": 1, "hole_start": span_start, "hole_size": H,
               "gpus": [{"bus": i + 2, "vendor": d["vendor"], "device": d["device"],
                         "class": d["class"], "db_bar": a.db_bar,
                         "bar0": d["base"], "size0": d["sz"], "doorbell": db_addr[i],
                         "db_size": d["db_sz"], "lo": B[i], "hi": E[i]}
                        for i, d in enumerate(info)]}
    spec = importlib.util.spec_from_file_location("rom_profile",
                                                 Path(__file__).with_name("compile-rom-profile.py"))
    compiler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compiler)
    try:
        compiler.parse(profile)
        with a.profile_out.open("x") as f:
            json.dump(profile, f, indent=2)
            f.write("\n")
    except (ValueError, OSError) as exc:
        sys.exit(f"FATAL: profile rejected: {exc}")
    print(f"# Validated firmware profile: {a.profile_out}")
    print("# Compile this profile into src/fw/p2p-profile.h; see docs/20-build-rom.md")
    print("# Host-specific firmware and matching QEMU arguments are required.")
    print("# The upstream Q35 hole64-start property is read-only; firmware sets the base.")
    print()

    print("# ============ QEMU / PVE args ============")
    devs = [
        "-device x3130-upstream,id=usw0,bus=pcie.0",
    ]
    for i in range(n):
        devs.append(f"-device xio3130-downstream,id=dsp{i},bus=usw0,chassis={41+i},addr=0x{i:x}")
    for i, d in enumerate(info):
        devs.append(f"-device vfio-pci,host={d['bdf']},bus=dsp{i},rombar=0")
    args = f"-bios {a.rom} " \
           f"-global q35-pcihost.pci-hole64-size={hx(H)} -debugcon file:/tmp/p2p-sea.log " \
           f"-global isa-debugcon.iobase=0x402 " + " ".join(devs)
    print(args)
    print()
    if a.vmid:
        print(f"# qm set {a.vmid} --args \"<quote the line above>\"")
        print(f"# NOTE: run scripts/chassis-check.sh {a.vmid} FIRST (PVE pci-bridge chassis_nr collisions)")
    print()
    print("# ============ host preflight ============")
    print("# 1) all BAR0s above must equal the identity addrs (sysfs already showed them)")
    print("# 2) Verify ACS authorization and scope per docs/36-acs-policy.md")
    print("# 3) GPUs already bound to vfio-pci; the guard never detaches host drivers")
    print("# 4) dmesg clean of PSP/microcode errors before first boot; kdb=0")

if __name__ == "__main__":
    main()
