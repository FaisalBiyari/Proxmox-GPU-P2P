#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Conservative offline RCCL channel evidence audit for one completed run.

Recognizes communicator-bound INIT/Channel records, not arbitrary P2P text.
No claim of physical switch routing or per-collective engine attribution.
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import stat
import sys

from rccl_validation import (check_metadata, current_boot_id, decode_json, private_dir,
                             require, summary, valid_config, unique_json_object, MIB, GIB,
                             reviewed_manifest, manifest_identity)

MAX_LOG = 64 * MIB
PREFIX = re.compile(r"^(?P<host>[^:\s]+):(?P<pid>\d+):\d+ \[(?P<dev>-?\d+)\] NCCL INFO (?P<msg>.*)$")
INIT = re.compile(r"^ncclCommInitRank(?:Config)? comm (0x[0-9a-fA-F]+) rank (\d+) nranks (\d+) "
                  r"cudaDev (\d+) (?:nvmlDev \d+ )?busId ([0-9a-fA-F]+) "
                  r"commId (0x[0-9a-fA-F]+)(?: .*?)? - Init COMPLETE$")
CHANNEL = re.compile(r"^Channel (\d+)(?:/(\d+))? : (\d+)\[([0-9a-fA-F]+)\] -> "
                     r"(\d+)\[([0-9a-fA-F]+)\](?: \[(?:send|receive)\])? via (.+?) "
                     r"comm (0x[0-9a-fA-F]+) nRanks (\d+)$")
DIRECT = re.compile(r"^P2P/(?:IPC(?:/read)?(?:/CE)?|direct pointer(?:/read)?)$")
COLL_OLD = re.compile(r"^(\d+) coll channels,")
COLL_NEW = re.compile(r"^comm:(0x[0-9a-fA-F]+), nRanks:(\d+), nNodes:(\d+), coll channels:(\d+) ")


no_duplicates = unique_json_object


def read_file(path, maximum=MAX_LOG):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid()
                and stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1 and 0 < s.st_size <= maximum,
                f"unsafe, empty or oversized file: {path}")
        data = f.read(maximum + 1)
        end = os.fstat(f.fileno())
        require(len(data) == s.st_size and
                (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns) ==
                (end.st_dev, end.st_ino, end.st_mode, end.st_uid, end.st_nlink, end.st_size,
                 end.st_mtime_ns, end.st_ctime_ns), f"changed/oversized file: {path}")
    return data.decode("utf-8", errors="strict")


def close(a, b):
    return type(a) in (int, float) and math.isfinite(a) and math.isclose(a, b, rel_tol=1e-12)


def receipt(report):
    require(isinstance(report, dict) and set(report) == {"version", "kind", "config",
            "ranks", "trials", "summary", "transport"}
            and type(report["version"]) is int and report["version"] == 3
            and report["kind"] == "rocm-rccl-fp32-sum"
            and report["transport"] == "NOT_VERIFIED", "not a v3 RCCL numerical receipt")
    c = report["config"]
    valid_config(c)
    check_metadata(report["ranks"], c)
    results = report["trials"]
    require(isinstance(results, list) and len(results) == c["warmup"] + c["iters"],
            "missing trial results")
    computed = summary(results, c)
    for r in results:
        times = r["rank_seconds"]
        require(isinstance(times, list) and len(times) == c["ranks"] and all(type(v) in (int, float)
                and math.isfinite(v) and v > 0 for v in times), "invalid per-rank durations")
        elapsed = max(times)
        algo = c["size_mib"] * MIB / GIB / elapsed
        require(close(r["slowest_seconds"], elapsed) and close(r["algobw_gib_s"], algo)
                and close(r["busbw_gib_s"], algo * 2 * (c["ranks"] - 1) / c["ranks"]),
                "inconsistent bandwidth receipt")
    supplied = report["summary"]
    require(isinstance(supplied, dict) and set(supplied) == set(computed)
            and all(close(supplied[k], v) for k, v in computed.items()),
            "inconsistent numerical summary")
    return c


def rank_log(text, meta, n):
    rank = meta["rank"]
    messages = []
    for line in text.splitlines():
        if "NCCL WARN" in line:
            raise RuntimeError(f"rank {rank}: RCCL warning requires review: {line[:300]}")
        match = PREFIX.fullmatch(line)
        if match:
            require(int(match["pid"]) == meta["pid"] and match["host"] == meta["host"],
                    f"rank {rank}: foreign process/host in log")
            msg = match["msg"]
            if ("Init COMPLETE" in msg or COLL_OLD.match(msg) or COLL_NEW.match(msg)
                    or (msg.startswith("Channel") and " via " in msg)):
                require(int(match["dev"]) == rank, f"rank {rank}: foreign evidence device")
            messages.append(msg)
        elif (" via " in line and "Channel" in line) or "Init COMPLETE" in line:
            raise RuntimeError(f"rank {rank}: unrecognized RCCL evidence format")
    # Exactly one communicator in this script. Never combine unrelated runs.
    init = [INIT.fullmatch(m) for m in messages if "Init COMPLETE" in m]
    require(len(init) == 1 and init[0] is not None, f"rank {rank}: missing/ambiguous communicator init")
    comm, local, size, dev, bus, comm_id = init[0].groups()
    require(int(local) == int(dev) == rank and int(size) == n and int(bus, 16) > 0,
            f"rank {rank}: communicator rank/device mismatch")
    channels = set()
    edges = set()
    transports = set()
    bus_edges = set()
    for m in messages:
        old, new = COLL_OLD.match(m), COLL_NEW.match(m)
        if old:
            channels.add(int(old[1]))
        if new:
            require(new[1] == comm and int(new[2]) == n and int(new[3]) == 1,
                    f"rank {rank}: foreign channel summary")
            channels.add(int(new[4]))
        if " via " not in m or not m.startswith("Channel"):
            continue
        edge = CHANNEL.fullmatch(m)
        require(edge is not None, f"rank {rank}: unrecognized channel transport record: {m[:250]}")
        ch, conn, src, src_bus, dst, dst_bus, path, ptr, size = edge.groups()
        ch, src, dst = int(ch), int(src), int(dst)
        require(ptr == comm and int(size) == n and src == rank and
                0 <= dst < n and src != dst and 0 <= ch < 1024,
                f"rank {rank}: foreign/invalid channel edge")
        require(DIRECT.fullmatch(path) is not None,
                f"rank {rank}: non-qualified transport {path!r} on {src}->{dst}")
        transports.add(path)
        edges.add((ch, src, dst))
        bus_edges.add((src, int(src_bus,16), dst, int(dst_bus,16)))
    require(len(channels) == 1 and 1 <= next(iter(channels)) <= 1024,
            f"rank {rank}: missing/ambiguous collective channel count")
    count = next(iter(channels))
    require(all(any(ch == i for ch, _, _ in edges) for i in range(count)),
            f"rank {rank}: missing collective channel evidence")
    return {"comm_id": int(comm_id, 16), "bus": int(bus, 16), "channels": count,
            "edges": edges, "bus_edges": bus_edges, "transports": transports}


def connected(edges, n):
    # Strong connectivity, checked in both directions. This does not demand
    # all N*(N-1) links: ring/tree collectives legitimately use subsets.
    for reverse in (False, True):
        seen = {0}
        while True:
            more = seen | {a if reverse else b for a, b in edges
                           if (b if reverse else a) in seen}
            if more == seen:
                break
            seen = more
        if len(seen) != n:
            return False
    return True


def packed_guest_bdfs(bdfs, n):
    require(isinstance(bdfs, list) and len(bdfs) == n
            and all(isinstance(bdf, str) and
                    re.fullmatch(r"0000:[0-9a-f]{2}:00\.0", bdf) for bdf in bdfs),
            "expected reviewed guest GPU BDFs")
    values = {int(bdf.replace(":", "").replace(".", ""), 16) for bdf in bdfs}
    require(len(values) == n and 0 not in values, "duplicate/invalid reviewed PCI identity")
    return values


def check_run_context(report, directory, boot):
    require(all(r["log_dir"] == str(directory) and r["boot_id"] == boot
                for r in report["ranks"]), "receipt is not from this directory and guest boot")


def audit(report, logs, manifest):
    c = receipt(report)
    n = c["ranks"]
    manifest_identity(manifest, n)
    check_metadata(report["ranks"], c, manifest)
    expected = packed_guest_bdfs(manifest["bdfs"], n)
    require(isinstance(logs, list) and len(logs) == n, "missing rank logs")
    parsed = [rank_log(log, meta, n) for log, meta in zip(logs, report["ranks"])]
    require(len({p["comm_id"] for p in parsed}) == 1 and parsed[0]["comm_id"] != 0,
            "logs are not from the same communicator")
    require(len({p["bus"] for p in parsed}) == n, "duplicate GPU PCI identity in RCCL logs")
    require({p["bus"] for p in parsed} == expected,
            "RCCL GPU PCI inventory differs from reviewed guest manifest")
    for p, record in zip(parsed, report["ranks"]):
        want = int(record["pci_bdf"].replace(":", "").replace(".", ""), 16)
        require(p["bus"] == want, "RCCL rank PCI identity differs from pre-collective HIP mapping")
    require(len({p["channels"] for p in parsed}) == 1, "inconsistent channel counts")
    for p in parsed:
        for a, a_bus, b, b_bus in p["bus_edges"]:
            require(a_bus == parsed[a]["bus"] and b_bus == parsed[b]["bus"],
                    f"channel {a}->{b}: PCI identity differs from communicator")
    count = parsed[0]["channels"]
    edges = set().union(*(p["edges"] for p in parsed))
    for ch in range(count):
        require(connected({(a,b) for i,a,b in edges if i == ch}, n),
                f"channel {ch}: incomplete directed connectivity evidence")
    return {"ranks": n, "collective_channels": count, "observed_edges": len(edges),
            "transports": sorted(set().union(*(p["transports"] for p in parsed))),
            "rank_bus_ids": [format(p["bus"], "x") for p in parsed]}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--log-dir", required=True, type=Path)
    p.add_argument("--manifest", required=True, type=Path, help="reviewed guest-expected.json")
    p.add_argument("--sha256", required=True, help="independently recorded host manifest digest")
    args = p.parse_args(argv)
    directory = private_dir(args.log_dir)
    boot = current_boot_id()
    report = decode_json(read_file(directory / "numerical.json", 4*MIB))
    c = receipt(report)
    check_run_context(report, directory, boot)
    manifest = reviewed_manifest(args.manifest, args.sha256, c["ranks"])
    expected = {f"rank-{i}.log" for i in range(c["ranks"])}
    require({p.name for p in directory.glob("rank-*.log")} == expected,
            "unexpected or missing rank logs")
    evidence = audit(report, [read_file(directory / f"rank-{i}.log") for i in range(c["ranks"])], manifest)
    require(current_boot_id() == boot and reviewed_manifest(args.manifest, args.sha256, c["ranks"]) == manifest,
            "guest boot or manifest changed during transport audit")
    evidence.update(boot_id=boot, manifest_sha256=args.sha256)
    print("EVIDENCE " + json.dumps(evidence, sort_keys=True))
    print("RCCL TRANSPORT EVIDENCE PASS: observed communicator channels use qualified direct P2P paths")
    print("This does not prove which path each operation used or physical switch-local routing.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"RCCL TRANSPORT NOT QUALIFIED: {exc}", file=sys.stderr)
        sys.exit(1)
