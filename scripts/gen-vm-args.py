#!/usr/bin/env python3
"""
gen-vm-args.py — generate a CONSISTENT set of:
  1. SeaBIOS p2p tables (for patches/seabios/0001-*.patch)
  2. QEMU/PVE VM arguments (virtual switch + hole64 + ROM)
  3. Host preflight checklist
from live host sysfs. NEVER hand-copy hex constants — that is how campaigns die.

Run ON THE PROXMOX HOST as root. Example:
    ./gen-vm-args.py --gpus 0000:26:00.0,0000:29:00.0,0000:2c:00.0,0000:2f:00.0

MIT licensed. Output is deterministic for given inputs.
"""
import argparse, os, sys

SYS = "/sys/bus/pci/devices"
MIB = 0x100000

def read_resource(bdf, idx):
    path = f"{SYS}/{bdf}/resource"
    if not os.path.exists(path):
        sys.exit(f"FATAL: {path} missing (device absent?)")
    line = open(path).read().splitlines()[idx]
    lo, hi, flags = (int(x, 16) for x in line.split())
    if lo == 0 and hi == 0:
        return None
    return lo, hi, flags

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpus", required=True,
                    help="comma-separated host BDFs, will be sorted by BAR0")
    ap.add_argument("--db-bar", type=int, default=2,
                    help="doorbell BAR index to give an in-window slot (default 2)")
    ap.add_argument("--db-size", default=None,
                    help="doorbell BAR size e.g. 4M (needed when host firmware leaves "
                         "it unassigned; default: sysfs, else 16M safe slot)")
    ap.add_argument("--vmid", type=int, help="also print 'qm set' command for this VMID")
    ap.add_argument("--rom", default="/var/lib/vz/template/qemu/seabios-p2p.bin")
    a = ap.parse_args()

    gpus = sorted(g.strip() for g in a.gpus.split(",") if g.strip())
    n = len(gpus)
    if n < 2:
        sys.exit("FATAL: need >= 2 GPUs")
    if n > 8:
        sys.exit("FATAL: >8 GPUs untested")

    # resource file = ONE line per BAR (64-bit pairs merged): BARn -> line n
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
        db_sz = (db[1] - db[0] + 1) if db else ext_db
        if db_sz is None:
            db_sz = 16 << 20
            print(f"# WARNING: {g} doorbell BAR{a.db_bar} unassigned on host and "
                  f"--db-size not given; assuming 16M slot (harmless over-allocation)",
                  file=sys.stderr)
        info.append({"bdf": g, "base": bar0[0], "sz": bar0[1] - bar0[0] + 1,
                     "db_sz": db_sz})
    info.sort(key=lambda d: d["base"])

    sz = {d["sz"] for d in info}
    if len(sz) != 1:
        sys.exit("FATAL: mixed BAR0 sizes not supported by generator (edit by hand + validate)")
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
    H = 1
    while True:
        aligned = span_start // H * H
        if aligned + H >= span_end:
            break
        H <<= 1
    span_start = aligned

    def hx(v): return f"0x{v:x}"

    print("# ============ SeaBIOS tables -> patches/seabios/*.patch ============")
    print("# guest bus numbers: bus of GPU i = i+2 (x3130 USW sec=1, DSPs sec=2..)")
    print("static const struct p2p_bar_id p2p_bar_ids[] = {")
    for i, d in enumerate(info):
        bus = i + 2
        print(f"    {{ {bus}, 0, {hx(d['base'])}ULL }},  /* host {d['bdf']} BAR0 identity */")
        if DB:
            print(f"    {{ {bus}, {a.db_bar}, {hx(db_addr[i])}ULL }},  /* host {d['bdf']} doorbell (no identity needed) */")
    print("};")
    print()
    print("static const struct p2p_window p2p_windows[] = {")
    print(f"    {{ 1, {hx(span_start)}ULL, {hx(span_end-1)}ULL }},  /* switch upstream: full span */")
    for i in range(n):
        print(f"    {{ {i+2}, {hx(B[i])}ULL, {hx(E[i]-1)}ULL }},")
    print("};")
    print()
    print("# ============ QEMU / PVE args ============")
    devs = [
        "-device x3130-upstream,id=usw0,bus=pcie.0",
    ]
    for i in range(n):
        devs.append(f"-device xio3130-downstream,id=dsp{i},bus=usw0,chassis={41+i},addr=0x{i:x}")
    for i, d in enumerate(info):
        devs.append(f"-device vfio-pci,host={d['bdf']},bus=dsp{i},rombar=0")
    args = f"-bios {a.rom} -global q35-pcihost.pci-hole64-start={hx(span_start)} " \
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
    print("# 2) ACS: scripts/acs-clear.sh --gpus <list>  (and persist via systemd/ units)")
    print("# 3) GPUs bound to vfio-pci (hooks/vm-guard.sh does this + safety contract)")
    print("# 4) dmesg clean of PSP/microcode errors before first boot; kdb=0")

if __name__ == "__main__":
    main()
