#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""CPU-only distributed exercise of the actual numerical loop; never RCCL evidence."""
import argparse
from datetime import timedelta
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rccl_validation as v
import torch
import torch.distributed as dist


def scalar_base(i, rank):
    x = (i ^ ((rank + 1)*0x1b873593)) & 0xffffffff
    x = ((x ^ (x >> 16))*0x7feb352d) & 0xffffffff
    x = ((x ^ (x >> 15))*0x45d9f3b) & 0xffffffff
    return (((x ^ (x >> 16)) & 1023) << 3) + rank + 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fault", choices=("none","tail","nan","stale"), default="none")
    args = p.parse_args()
    n = int(os.environ["WORLD_SIZE"])
    rank = v.launch_identity(os.environ, n)
    c = dict(ranks=n,size_mib=1,iters=2,warmup=1,timeout_seconds=30)
    torch.set_num_threads(1)
    v.CHUNK = 16384  # exercise multiple readback chunks even at 1 MiB
    local, work, expected = v.prepare(torch,"cpu",rank,c)
    for i in (0,1,16383,16384,work.numel()-1):
        assert local[i].item() == scalar_base(i,rank)
        assert expected[i].item() == sum(scalar_base(i,r) for r in range(n))
    del local, work, expected
    dist.init_process_group("gloo",timeout=timedelta(seconds=30))
    group = dist.new_group(list(range(n)),backend="gloo",timeout=timedelta(seconds=30))
    assert v.gather(dist, {"rank": rank, "text": "control"}, n) == [
        {"rank": i, "text": "control"} for i in range(n)]

    def mutate(t, r, trial):
        if r == 1 and trial == 2:
            if args.fault == "tail":
                t[-1] += 1
            elif args.fault == "nan":
                t[-1] = float("nan")
            elif args.fault == "stale":
                t[-1] = sum(scalar_base(t.numel()-1,i) for i in range(n))

    error = None
    try:
        with torch.no_grad():
            results = v.run_trials(torch,dist,group,"cpu",lambda:None,rank,c,mutate=mutate)
        v.summary(results,c)
    except v.Refuse as exc:
        error = str(exc)
    outcomes = v.gather(dist,error,n)
    if args.fault == "none":
        assert outcomes == [None]*n, outcomes
        if rank == 0:
            print(f"CPU GLOO SMOKE PASS ranks={n} verified_trials=3 (NOT RCCL)",flush=True)
        dist.destroy_process_group(group)
        dist.barrier()
        dist.destroy_process_group()
        return 0
    # Every rank must detect rank 1's corruption via the independent control group.
    assert all(e and "full-tensor mismatch" in e and "'rank': 1" in e
               and "'index': 262143" in e for e in outcomes), outcomes
    assert len(set(outcomes)) == 1
    if rank == 0:
        print(f"CPU GLOO EXPECTED REFUSAL fault={args.fault} all_ranks={n} {error}",flush=True)
    dist.destroy_process_group(group)
    dist.barrier()
    dist.destroy_process_group()
    return 1


if __name__ == "__main__":
    sys.exit(main())
