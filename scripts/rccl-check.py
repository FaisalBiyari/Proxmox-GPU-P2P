#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ROCm-only, single-node, all-rank FP32 SUM validation under torchrun."""
from datetime import timedelta
import json
import os
import socket
import sys

from rccl_validation import (check_metadata, config, current_boot_id, exclusive_text, gather,
                             launch_identity, parser, private_dir, require,
                             run_trials, summary, valid_config, VISIBILITY, TUNING,
                             reviewed_manifest, hip_snapshot, validate_hip)


def main(argv=None):
    args = parser().parse_args(argv)
    c = config(args)
    valid_config(c)
    rank = launch_identity(os.environ, c["ranks"])
    require(os.geteuid() != 0, "run as the dedicated unprivileged guest user")
    os.umask(0o077)
    manifest = reviewed_manifest(args.manifest, args.sha256, c["ranks"])
    directory = private_dir(args.log_dir)
    boot = current_boot_id()
    require(not (directory / "numerical.json").exists(), "run directory already contains a receipt")
    log = directory / f"rank-{rank}.log"
    # Exclusive reservation prevents stale log reuse. RCCL opens this file itself.
    exclusive_text(log, "")
    os.environ["NCCL_DEBUG"] = "INFO"
    os.environ["NCCL_DEBUG_SUBSYS"] = "INIT,GRAPH,P2P,SHM,NET"
    os.environ["NCCL_DEBUG_FILE"] = str(log)
    os.environ["TORCH_NCCL_ASYNC_ERROR_HANDLING"] = "1"

    # These settings must precede import/initialization of the HIP/NCCL runtime.
    import torch
    import torch.distributed as dist

    require(torch.version.hip and torch.cuda.is_available(),
            "a working AMD ROCm PyTorch installation is required (not CUDA or CPU)")
    require(dist.is_available() and dist.is_gloo_available() and dist.is_nccl_available(),
            "PyTorch must provide both CPU Gloo and ROCm RCCL (nccl backend)")
    require(torch.cuda.device_count() == c["ranks"], "visible GPU count differs from --ranks")
    torch.set_num_threads(1)
    initial = validate_hip(hip_snapshot(c["ranks"]), manifest, c["ranks"])
    torch.cuda.set_device(rank)  # before any process-group creation
    require(torch.cuda.current_device() == rank, "failed to select rank-local GPU")
    def verify_context():
        require(current_boot_id() == boot and
                reviewed_manifest(args.manifest, args.sha256, c["ranks"]) == manifest,
                "guest boot or reviewed manifest changed during collective run")
        require(torch.cuda.device_count() == c["ranks"] and torch.cuda.current_device() == rank,
                "PyTorch GPU selection changed")
        require(hip_snapshot(c["ranks"], rank) == initial, "HIP ordinal-to-PCI mapping changed")

    verify_context()
    device = torch.device("cuda", rank)
    prop = torch.cuda.get_device_properties(device)
    run_id = os.environ.get("TORCHELASTIC_RUN_ID", "")
    require(run_id and run_id != "none", "use torchrun --standalone --nnodes=1")
    record = {"rank": rank, "local_rank": rank, "visible_count": torch.cuda.device_count(),
              "pid": os.getpid(), "host": socket.gethostname(), "run_id": run_id,
              "log_dir": str(directory), "boot_id": boot,
              "config": c, "manifest": manifest, "hip_inventory": initial,
              "pci_bdf": initial["bdfs"][rank], "device": str(prop.name),
              "uuid": str(getattr(prop, "uuid", "") or ""),
              "runtime": {"torch": str(torch.__version__), "hip": str(torch.version.hip),
                          "rccl": str(torch.cuda.nccl.version())},
              "environment": {k: os.environ.get(k) for k in VISIBILITY + TUNING}}
    timeout = timedelta(seconds=c["timeout_seconds"])
    # Independent CPU control plane. Metadata and failure aggregation must
    # not rely on the very GPU collective whose numerical correctness is tested.
    dist.init_process_group(backend="gloo", init_method="env://", timeout=timeout)
    require(dist.get_rank() == rank and dist.get_world_size() == c["ranks"],
            "distributed group disagrees with torchrun")
    metadata = gather(dist, record, c["ranks"])
    check_metadata(metadata, c, manifest)
    verify_context()
    # All ranks must complete their local pre-collective identity check.
    dist.barrier()
    if rank == 0:
        print("CONFIG " + json.dumps({"config": c, "ranks": metadata}, sort_keys=True), flush=True)
    group = dist.new_group(ranks=list(range(c["ranks"])), backend="nccl", timeout=timeout)
    with torch.no_grad():
        results = run_trials(torch, dist, group, device, lambda: torch.cuda.synchronize(device),
                             rank, c)
    stats = summary(results, c)
    verify_context()
    # Normal teardown is collective and checked. On failure, propagate a
    # nonzero worker exit; torchrun must terminate peers (no retry/restart).
    dist.destroy_process_group(group)
    verify_context()
    dist.barrier()
    dist.destroy_process_group()
    if rank == 0:
        verify_context()
        report = {"version": 3, "kind": "rocm-rccl-fp32-sum", "config": c,
                  "ranks": metadata, "trials": results, "summary": stats,
                  "transport": "NOT_VERIFIED"}
        exclusive_text(directory / "numerical.json",
                       json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
        print("SUMMARY " + json.dumps(stats, sort_keys=True), flush=True)
        print(f"RCCL NUMERICAL PASS ranks={c['ranks']} verified_trials={len(results)} "
              f"timed_trials={c['iters']} words_per_rank={c['size_mib']*(1<<20)//4} "
              "wrong=0 transport=NOT_VERIFIED", flush=True)
        print("After torchrun exits 0, run the manifest-bound transport audit "
              "with the reviewed guest manifest and independent host SHA-256; "
              "see docs/44-rccl-validation.md.", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"RCCL FAIL rank={os.environ.get('RANK', '?')}: {exc}", file=sys.stderr, flush=True)
        raise
