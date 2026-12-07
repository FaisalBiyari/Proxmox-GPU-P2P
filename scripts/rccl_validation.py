# SPDX-License-Identifier: MIT
"""Shared RCCL numerical contract; importable without PyTorch for offline tests."""
import argparse
import math
import json
import os
from pathlib import Path
import re
import stat
import statistics
import time

MIB = 1 << 20
GIB = 1 << 30
CHUNK = 1 << 20  # elements; bounded temporary CPU oracle/readback chunks
STEP = 8192
VISIBILITY = ("HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES",
              "GPU_DEVICE_ORDINAL", "HSA_OVERRIDE_GFX_VERSION")
TUNING = ("NCCL_P2P_DISABLE", "NCCL_P2P_LEVEL", "NCCL_P2P_DIRECT_DISABLE",
          "NCCL_SHM_DISABLE", "NCCL_ALGO", "NCCL_PROTO", "NCCL_MIN_NCHANNELS",
          "NCCL_MAX_NCHANNELS", "NCCL_CUMEM_ENABLE", "NCCL_CUMEM_HOST_ENABLE",
          "NCCL_P2P_USE_CUDA_MEMCPY", "NCCL_P2P_READ_ENABLE",
          "NCCL_IB_DISABLE", "NCCL_NET", "NCCL_SOCKET_IFNAME")


class Refuse(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise Refuse(message)


def bounded(lo, hi):
    def parse(value):
        if not re.fullmatch(r"[0-9]{1,10}", value) or not lo <= int(value) <= hi:
            raise argparse.ArgumentTypeError(f"expected integer {lo}..{hi}")
        return int(value)
    return parse


def parser():
    p = argparse.ArgumentParser(description="Single-node ROCm FP32 all-reduce numerical validation")
    p.add_argument("--ranks", required=True, type=bounded(2, 8))
    p.add_argument("--size-mib", default=256, type=bounded(1, 1024))
    p.add_argument("--iters", default=30, type=bounded(1, 100))
    p.add_argument("--warmup", default=5, type=bounded(0, 10))
    p.add_argument("--timeout-seconds", default=120, type=bounded(30, 600))
    p.add_argument("--log-dir", required=True, type=Path,
                   help="new private directory from mktemp -d; one run only")
    return p


def launch_identity(env, n):
    def number(key):
        value = env.get(key, "")
        require(re.fullmatch(r"[0-9]{1,9}", value), f"missing/invalid torchrun {key}")
        return int(value)
    rank, local = number("RANK"), number("LOCAL_RANK")
    require(number("WORLD_SIZE") == number("LOCAL_WORLD_SIZE") == n
            and number("GROUP_RANK") == 0 and rank == local and 0 <= rank < n,
            "require one node, exact world size, one rank per visible GPU")
    require(env.get("TORCHELASTIC_RESTART_COUNT", "0") == "0",
            "restarted workers are not accepted; use --max-restarts=0")
    return rank


def private_dir(path):
    require(path.is_absolute() and path.resolve(strict=True) == path and "%" not in str(path),
            "log directory must be canonical absolute, without symlinks or %")
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
            "log directory must be private and owned by this user (mktemp -d)")
    return path


def exclusive_text(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def config(args):
    return {k: getattr(args, k) for k in
            ("ranks", "size_mib", "iters", "warmup", "timeout_seconds")}


def valid_config(c):
    limits = {"ranks": (2, 8), "size_mib": (1, 1024), "iters": (1, 100),
              "warmup": (0, 10), "timeout_seconds": (30, 600)}
    require(isinstance(c, dict) and set(c) == set(limits), "invalid run configuration")
    for key, (lo, hi) in limits.items():
        require(type(c[key]) is int and lo <= c[key] <= hi, f"invalid {key}")
    # All inputs at any given element have the same sign. Every possible
    # partial SUM fits exactly in FP32 (integer magnitude <= 2**24).
    require(c["ranks"] * STEP * (c["iters"] + c["warmup"]) <= 2**24,
            "FP32 exact-integer bound exceeded")


def base_values(torch, indices, rank):
    # Explicit signed-int64 arithmetic, with products below INT64_MAX.
    # Rank identity is encoded in the low 3 bits of the positive magnitude.
    x = (indices ^ ((rank + 1) * 0x1b873593)) & 0xffffffff
    x = ((x ^ (x >> 16)) * 0x7feb352d) & 0xffffffff
    x = ((x ^ (x >> 15)) * 0x45d9f3b) & 0xffffffff
    x = x ^ (x >> 16)
    return ((x & 1023) << 3) + rank + 1


def prepare(torch, device, rank, c):
    valid_config(c)
    words = c["size_mib"] * MIB // 4
    local = torch.empty(words, dtype=torch.float32, device=device)
    expected = torch.empty(words, dtype=torch.float32, device="cpu")
    for start in range(0, words, CHUNK):
        end = min(words, start + CHUNK)
        idx = torch.arange(start, end, dtype=torch.int64, device="cpu")
        total = torch.zeros_like(idx)
        for r in range(c["ranks"]):
            values = base_values(torch, idx, r)
            total.add_(values)
            if r == rank:
                local[start:end].copy_(values.to(torch.float32))
        expected[start:end].copy_(total.to(torch.float32))
    return local, torch.empty_like(local), expected


def init_trial(tensor, local, trial):
    tensor.copy_(local)
    tensor.add_(trial * STEP)
    if trial % 2:
        tensor.neg_()


def verify(torch, tensor, expected, trial, n):
    require(tensor.dtype == torch.float32 and tensor.ndim == 1
            and tensor.numel() == expected.numel(), "unexpected output shape/dtype")
    wrong = nonfinite = 0
    first = None
    for start in range(0, tensor.numel(), CHUNK):
        end = min(tensor.numel(), start + CHUNK)
        actual = tensor[start:end].detach().to("cpu", copy=True)
        want = expected[start:end] + trial * STEP * n
        if trial % 2:
            want.neg_()
        bad = actual != want
        count = int(torch.count_nonzero(bad).item())
        wrong += count
        nonfinite += int(torch.count_nonzero(~torch.isfinite(actual)).item())
        if count and first is None:
            index = int(torch.nonzero(bad, as_tuple=False)[0, 0].item())
            # Strings preserve diagnostic NaN/Inf without invalid JSON.
            first = {"index": start + index, "actual": repr(float(actual[index].item())),
                     "expected": repr(float(want[index].item()))}
    return {"wrong": wrong, "nonfinite": nonfinite, "first": first}


CONTROL_BYTES = 65536


def gather(dist, value, n):
    # Explicit bounded JSON over CPU Gloo tensors. Avoid pickle and the
    # hidden NumPy dependency of PyTorch's all_gather_object implementation.
    import torch
    require(dist.get_backend() == "gloo" and dist.get_world_size() == n,
            "control group must be CPU Gloo with the expected size")
    payload = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    require(0 < len(payload) <= CONTROL_BYTES - 4, "control record exceeds bound")
    with torch.no_grad():
        send = torch.zeros(CONTROL_BYTES, dtype=torch.uint8, device="cpu")
        encoded = len(payload).to_bytes(4, "little") + payload
        send[:len(encoded)].copy_(torch.tensor(list(encoded), dtype=torch.uint8))
        received = [torch.empty_like(send) for _ in range(n)]
        dist.all_gather(received, send)
        result = []
        for buf in received:
            length = int.from_bytes(bytes(buf[:4].tolist()), "little")
            require(0 < length <= CONTROL_BYTES - 4, "invalid control record length")
            result.append(json.loads(bytes(buf[4:4+length].tolist()).decode("utf-8")))
        return result


def check_metadata(records, c):
    n = c["ranks"]
    require(isinstance(records, list) and len(records) == n and
            all(isinstance(r, dict) for r in records), "incomplete rank metadata")
    reference = records[0]
    pids = set()
    for rank, record in enumerate(records):
        require(isinstance(record, dict) and record.get("rank") == rank
                and record.get("local_rank") == rank and record.get("visible_count") == n
                and record.get("config") == c, f"rank {rank}: inconsistent launch/configuration")
        for key in ("host", "run_id", "log_dir", "runtime", "environment"):
            require(key in record and record[key] == reference.get(key), f"rank {rank}: mismatching {key}")
        pid = record.get("pid")
        require(type(pid) is int and pid > 0 and pid not in pids, "duplicate/invalid rank process")
        pids.add(pid)
    uuids = [r.get("uuid") for r in records]
    known = [u for u in uuids if u]
    require(len(set(known)) == len(known), "duplicate visible GPU UUID")


def trial_result(records, trial, c):
    n = c["ranks"]
    require(len(records) == n, "incomplete rank results")
    failures, durations = [], []
    for rank, record in enumerate(records):
        require(isinstance(record, dict) and record.get("rank") == rank
                and record.get("trial") == trial, "rank or trial sequence mismatch")
        wrong, nonfinite = record.get("wrong"), record.get("nonfinite")
        require(type(wrong) is int and type(nonfinite) is int and
                0 <= nonfinite <= wrong <= c["size_mib"] * MIB // 4,
                "invalid mismatch counters")
        if wrong or nonfinite or record.get("first") is not None:
            failures.append(record)
        seconds = record.get("seconds")
        require(type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0,
                f"rank {rank}: invalid elapsed time")
        durations.append(seconds)
    require(not failures, f"trial {trial}: full-tensor mismatch on ranks {failures}")
    elapsed = max(durations)
    algo = c["size_mib"] * MIB / GIB / elapsed
    bus = algo * 2 * (n - 1) / n
    require(math.isfinite(algo) and math.isfinite(bus) and algo > 0 and bus > 0,
            "invalid bandwidth")
    return {"trial": trial, "warmup": trial < c["warmup"],
            "rank_seconds": durations, "slowest_seconds": elapsed,
            "algobw_gib_s": algo, "busbw_gib_s": bus,
            "verified_ranks": n, "wrong": 0}


def run_trials(torch, dist, group, device, synchronize, rank, c, *, mutate=None):
    """One identical collective sequence on all ranks. mutate is test-only."""
    local, tensor, expected = prepare(torch, device, rank, c)
    results = []
    for trial in range(c["warmup"] + c["iters"]):
        init_trial(tensor, local, trial)
        synchronize()
        dist.barrier()  # CPU control plane; excluded from measurement
        start = time.perf_counter()
        dist.all_reduce(tensor, op=dist.ReduceOp.SUM, group=group)
        synchronize()
        seconds = time.perf_counter() - start
        if mutate is not None:
            mutate(tensor, rank, trial)
            synchronize()
        check = verify(torch, tensor, expected, trial, c["ranks"])
        records = gather(dist, {"rank": rank, "trial": trial, "seconds": seconds, **check},
                         c["ranks"])
        result = trial_result(records, trial, c)
        results.append(result)
        if rank == 0:
            print(f"VERIFIED trial={trial} phase={'warmup' if result['warmup'] else 'timed'} "
                  f"ranks={c['ranks']} words_per_rank={tensor.numel()} wrong=0 "
                  f"slowest_ms={1000*result['slowest_seconds']:.3f} "
                  f"algobw={result['algobw_gib_s']:.3f} GiB/s "
                  f"busbw={result['busbw_gib_s']:.3f} GiB/s", flush=True)
    return results


def summary(results, c):
    require(len(results) == c["warmup"] + c["iters"], "incomplete trial sequence")
    rates = []
    for i, r in enumerate(results):
        require(r["trial"] == i and r["verified_ranks"] == c["ranks"]
                and r["wrong"] == 0 and r["warmup"] == (i < c["warmup"]),
                "incomplete verification")
        if not r["warmup"]:
            rates.append(r["busbw_gib_s"])
    require(len(rates) == c["iters"] and all(math.isfinite(v) and v > 0 for v in rates),
            "invalid measured samples")
    return {"min_busbw_gib_s": min(rates), "median_busbw_gib_s": statistics.median(rates),
            "max_busbw_gib_s": max(rates)}
