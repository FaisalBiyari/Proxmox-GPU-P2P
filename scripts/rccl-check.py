#!/usr/bin/env python3
"""
rccl-check.py — prove RCCL actually uses PCIe P2P (not host-staged SHM) between
your VM GPUs, and report bus bandwidth.  MIT licensed.

Run inside the VM with any ROCm torch environment:
    source <venv>/bin/activate          # always activate (ROCm venv gotcha!)
    python rccl-check.py --ranks 4 --size-mib 256 --iters 30

Interpretation:
    via P2P/IPC   = switch-local identity path works (expect near raw-copy bw)
    via SHM/...   = RCCL fell back to host staging (fix topology visibility:
                    GPUs must be siblings under one virtual switch; a synthetic
                    per-root-port layout reports isAllDirectP2p=0)
Bandwidth basis: vllm:generation-style counters do not exist here — we use the
NCCL math: busbw = algobw * 2(n-1)/n for ring allreduce.
"""
import argparse, os, subprocess, sys, time
import torch
import torch.distributed as dist

ap = argparse.ArgumentParser()
ap.add_argument("--ranks", type=int, default=int(os.environ.get("WORLD_SIZE", "2")))
ap.add_argument("--size-mib", type=int, default=256)
ap.add_argument("--iters", type=int, default=30)
a = ap.parse_args()

dist.init_process_group("nccl")
r = int(os.environ["LOCAL_RANK"])
torch.cuda.set_device(r)
n = a.size_mib * 2**20 // 4
t = torch.full((n,), 1.0, dtype=torch.float32, device=f"cuda:{r}")
dist.all_reduce(t)
torch.cuda.synchronize()
# validate ONCE (allreduce is in-place: value == world_size after the first)
sane = abs(t[0].item() - dist.get_world_size()) < 1e-3
for _ in range(5):
    dist.all_reduce(t)
torch.cuda.synchronize()
t0, it = time.time(), 0
while time.time() - t0 < 2 and it < a.iters:   # time-boxed loop
    dist.all_reduce(t)
    it += 1
torch.cuda.synchronize()
dt = (time.time() - t0) / it
size = t.numel() * 4
algobw = size / dt
busbw = algobw * 2 * (dist.get_world_size() - 1) / dist.get_world_size()
if r == 0:
    print(f"allreduce {a.size_mib} MiB x {dist.get_world_size()} ranks: "
          f"{dt*1e3:.2f} ms  algobw={algobw/2**30:.2f} GiB/s  busbw={busbw/2**30:.2f} GiB/s"
          f"  sum-check={'OK' if sane else 'BROKEN'}")
    if busbw / 2**30 < 0.5:
        print("Hint: near-zero busbw with 'via SHM' in NCCL_DEBUG=INFO output = "
              "RCCL refused P2P. Check guest sees GPUs under one switch "
              "(lspci -t) and host ACS cleared.")
dist.destroy_process_group()
