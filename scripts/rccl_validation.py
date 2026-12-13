# SPDX-License-Identifier: MIT
"""Shared RCCL numerical contract; importable without PyTorch for offline tests."""
import argparse
import ctypes
import importlib.util
import math
import json
import os
from pathlib import Path
import re
import stat
import statistics
import time
import uuid

MIB = 1 << 20
GIB = 1 << 30
CHUNK = 1 << 20  # elements; bounded temporary CPU oracle/readback chunks
STEP = 8192
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")
HIP_LIBRARY = re.compile(r"libamdhip64\.so(?:\.[0-9]+)*")
MAPS_MAX = 8 * MIB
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
    p = argparse.ArgumentParser(description="Single-node ROCm FP32 all-reduce numerical validation", allow_abbrev=False)
    p.add_argument("--ranks", required=True, type=bounded(2, 8))
    p.add_argument("--size-mib", default=256, type=bounded(1, 1024))
    p.add_argument("--iters", default=30, type=bounded(1, 100))
    p.add_argument("--warmup", default=5, type=bounded(0, 10))
    p.add_argument("--timeout-seconds", default=120, type=bounded(30, 600))
    p.add_argument("--manifest", required=True, type=Path, help="reviewed guest-expected.json")
    p.add_argument("--sha256", required=True, help="independently recorded host manifest digest")
    p.add_argument("--log-dir", required=True, type=Path,
                   help="new private directory from mktemp -d; one run only")
    return p


def manifest_identity(value, n):
    require(isinstance(value, dict) and set(value) == {"sha256", "vmid", "bdfs"}
            and isinstance(value["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", value["sha256"])
            and isinstance(value["vmid"], str) and re.fullmatch(r"[1-9][0-9]{2,8}", value["vmid"]),
            "invalid reviewed manifest identity")
    bdfs = value["bdfs"]
    require(isinstance(bdfs, list) and len(bdfs) == n
            and all(isinstance(b, str) and re.fullmatch(r"0000:[0-9a-f]{2}:00\.0", b)
                    and b != "0000:00:00.0" for b in bdfs)
            and len(set(bdfs)) == n and bdfs == sorted(bdfs),
            "invalid reviewed guest PCI inventory")
    return value


def reviewed_manifest(path, digest, n):
    spec = importlib.util.spec_from_file_location(
        "rccl_guest_manifest", Path(__file__).resolve().with_name("verify-identity.py"))
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    manifest = verifier.read_manifest(path, digest, verifier.compiler())
    return manifest_identity({"sha256": digest, "vmid": manifest["vmid"],
                              "bdfs": sorted(g["bdf"] for g in manifest["gpus"])}, n)


def canonical_bdf(value):
    require(isinstance(value, str), "invalid HIP PCI identity")
    if len(value) == 16 and value.startswith("0000"):
        value = value[4:]
    value = value.lower()
    require(BDF.fullmatch(value) is not None, "invalid full HIP PCI BDF")
    return value


def library_identity(record):
    require(isinstance(record, dict) and set(record) == {"path", "major", "minor", "inode"}
            and bounded_text(record["path"], 4096)
            and Path(record["path"]).is_absolute()
            and str(Path(record["path"])) == record["path"]
            and ".." not in Path(record["path"]).parts
            and "\\" not in record["path"]
            and HIP_LIBRARY.fullmatch(Path(record["path"]).name) is not None
            and all(type(record[k]) is int and 0 <= record[k] < 2**64
                    for k in ("major", "minor", "inode"))
            and record["inode"] > 0, "invalid HIP runtime mapping")
    return record


def mapped_hip_library(text):
    """Require one unambiguous, already-mapped AMD HIP DSO, never load another."""
    require(isinstance(text, str) and len(text) <= MAPS_MAX, "oversized process maps")
    records = {}
    executable = set()
    for line in text.splitlines():
        parts = line.split(maxsplit=5)
        if len(parts) != 6:
            continue
        address, perms, offset, dev, inode, path = parts
        if not HIP_LIBRARY.fullmatch(Path(path.removesuffix(" (deleted)")).name):
            continue
        require(not path.endswith(" (deleted)") and re.fullmatch(r"[0-9a-fA-F]+:[0-9a-fA-F]+", dev)
                and re.fullmatch(r"[0-9]+", inode), "deleted or malformed HIP runtime mapping")
        major, minor = (int(x, 16) for x in dev.split(":"))
        info = library_identity({"path": path, "major": major, "minor": minor, "inode": int(inode)})
        key = (path, major, minor, info["inode"])
        records[key] = info
        if "x" in perms:
            executable.add(key)
    require(len(records) == 1 and len(executable) == 1,
            "require exactly one already-loaded executable libamdhip64 runtime")
    return next(iter(records.values()))


def current_hip_library():
    with open("/proc/self/maps", "r", encoding="utf-8", errors="strict") as f:
        return mapped_hip_library(f.read(MAPS_MAX + 1))


def check_mapped_file(record):
    info = Path(record["path"]).stat()
    require(stat.S_ISREG(info.st_mode) and
            (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino) ==
            (record["major"], record["minor"], record["inode"]),
            "mapped HIP runtime file identity changed")


def hip_snapshot(n, rank=None):
    """Use the HIP C ABI of the runtime already resident in this process.

    RTLD_NOLOAD is essential: opening a second library by SONAME could
    enumerate a different device mapping than the PyTorch runtime.
    """
    require(type(n) is int and 2 <= n <= 8, "invalid HIP count")
    require(rank is None or type(rank) is int and 0 <= rank < n, "invalid HIP rank")
    record = current_hip_library()
    check_mapped_file(record)
    require(hasattr(os, "RTLD_NOLOAD"), "Linux RTLD_NOLOAD is required")
    library = ctypes.CDLL(record["path"], mode=os.RTLD_NOLOAD | os.RTLD_LOCAL | os.RTLD_NOW)
    for name, arguments in (("hipGetDeviceCount", [ctypes.POINTER(ctypes.c_int)]),
                            ("hipGetDevice", [ctypes.POINTER(ctypes.c_int)]),
                            ("hipDeviceGetPCIBusId", [ctypes.POINTER(ctypes.c_char),
                                                     ctypes.c_int, ctypes.c_int])):
        fn = getattr(library, name)
        fn.argtypes = arguments
        fn.restype = ctypes.c_int

    count = ctypes.c_int(-1)
    require(library.hipGetDeviceCount(ctypes.byref(count)) == 0 and count.value == n,
            "HIP runtime visible count differs from reviewed rank count")
    bdfs = []
    for ordinal in range(n):
        buf = ctypes.create_string_buffer(32)
        require(library.hipDeviceGetPCIBusId(buf, len(buf), ordinal) == 0 and b"\0" in buf.raw,
                "HIP PCI identity query failed or returned unterminated data")
        bdfs.append(canonical_bdf(buf.value.decode("ascii", errors="strict")))
    require(len(set(bdfs)) == n, "duplicate HIP PCI identity")
    if rank is not None:
        selected = ctypes.c_int(-1)
        require(library.hipGetDevice(ctypes.byref(selected)) == 0 and selected.value == rank,
                "HIP current device differs from rank-local PyTorch device")
    check_mapped_file(record)
    require(current_hip_library() == record, "HIP runtime mapping changed during enumeration")
    return {"library": record, "bdfs": bdfs}


def validate_hip(snapshot, manifest, n):
    manifest_identity(manifest, n)
    require(isinstance(snapshot, dict) and set(snapshot) == {"library", "bdfs"},
            "invalid HIP enumeration evidence")
    library_identity(snapshot["library"])
    bdfs = snapshot["bdfs"]
    require(isinstance(bdfs, list) and len(bdfs) == n and
            all(isinstance(b, str) and BDF.fullmatch(b) for b in bdfs)
            and len(set(bdfs)) == n and sorted(bdfs) == manifest["bdfs"],
            "HIP PCI inventory differs from reviewed manifest")
    return snapshot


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
    uid = os.getuid()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == uid and stat.S_IMODE(s.st_mode) == 0o700,
            "log directory must be private and owned by this user (0700, mktemp -d)")
    for parent in path.parents:
        st = parent.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid in (0, uid)
                and (not st.st_mode & 0o022 or st.st_uid == 0 and st.st_mode & stat.S_ISVTX),
                "unsafe log directory ancestry")
    return path


def exclusive_text(path, text):
    raw = text.encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            require(f.write(raw) == len(raw), "short evidence write")
            f.flush()
            os.fsync(f.fileno())
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        # A failed publication is not a success receipt. Preserve the log
        # directory; this exact file is ours, never overwrite a prior file.
        path.unlink(missing_ok=True)
        raise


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


def unique_json_object(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def reject_json_constant(value):
    raise Refuse("nonfinite JSON constant")


def decode_json(payload):
    return json.loads(payload, object_pairs_hook=unique_json_object,
                      parse_constant=reject_json_constant)


def valid_boot_id(value):
    require(isinstance(value, str), "invalid boot ID")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise Refuse("invalid boot ID") from exc
    require(str(parsed) == value and parsed.int != 0, "invalid boot ID")
    return value


def current_boot_id(path=Path("/proc/sys/kernel/random/boot_id")):
    return valid_boot_id(path.read_text().strip())


def bounded_text(value, limit=512):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value == value.strip() and value.isprintable())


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
            result.append(decode_json(bytes(buf[4:4+length].tolist()).decode("utf-8")))
        return result


def check_metadata(records, c, expected_manifest=None):
    valid_config(c)
    n = c["ranks"]
    fields = {"rank", "local_rank", "visible_count", "config", "host", "run_id",
              "pid", "log_dir", "uuid", "device", "runtime", "environment", "boot_id",
              "manifest", "hip_inventory", "pci_bdf"}
    require(isinstance(records, list) and len(records) == n
            and all(isinstance(r, dict) and set(r) == fields for r in records),
            "incomplete or unexpected rank metadata")
    reference = records[0]
    pids = set()
    uuids = []
    for rank, record in enumerate(records):
        require(all(type(record[k]) is int for k in ("rank", "local_rank", "visible_count"))
                and record["rank"] == record["local_rank"] == rank
                and record["visible_count"] == n, f"rank {rank}: inconsistent rank identity")
        valid_config(record["config"])
        require(record["config"] == c, f"rank {rank}: inconsistent configuration")
        require(bounded_text(record["host"], 255)
                and re.fullmatch(r"[^:\s]+", record["host"])
                and bounded_text(record["run_id"]) and record["run_id"].lower() != "none"
                and bounded_text(record["log_dir"], 4096)
                and Path(record["log_dir"]).is_absolute()
                and str(Path(record["log_dir"])) == record["log_dir"]
                and ".." not in Path(record["log_dir"]).parts
                and "%" not in record["log_dir"]
                and bounded_text(record["device"]), "invalid rank text metadata")
        valid_boot_id(record["boot_id"])
        manifest_identity(record["manifest"], n)
        require(expected_manifest is None or record["manifest"] == expected_manifest,
                "rank manifest differs from independently reviewed host digest/inventory")
        validate_hip(record["hip_inventory"], record["manifest"], n)
        require(record["pci_bdf"] == record["hip_inventory"]["bdfs"][rank],
                f"rank {rank}: PCI identity differs from HIP ordinal")
        runtime = record["runtime"]
        require(isinstance(runtime, dict) and set(runtime) == {"torch", "hip", "rccl"}
                and all(bounded_text(v) and v.lower() not in ("none", "unknown")
                        for v in runtime.values()), "invalid runtime identity")
        env = record["environment"]
        require(isinstance(env, dict) and set(env) == set(VISIBILITY + TUNING)
                and all(v is None or isinstance(v, str) and len(v) <= 4096
                        and (not v or v.isprintable()) for v in env.values()),
                "invalid visibility/tuning metadata")
        for key in ("host", "run_id", "log_dir", "runtime", "environment", "boot_id",
                    "manifest", "hip_inventory"):
            require(record[key] == reference[key], f"rank {rank}: mismatching {key}")
        pid = record["pid"]
        require(type(pid) is int and 0 < pid <= 0x7fffffff and pid not in pids,
                "duplicate/invalid rank process")
        pids.add(pid)
        gpu_uuid = record["uuid"]
        require(isinstance(gpu_uuid, str) and (not gpu_uuid or bounded_text(gpu_uuid)
                and gpu_uuid.lower() not in ("none", "unknown")), "invalid GPU UUID")
        uuids.append(gpu_uuid.casefold())
    known = [u for u in uuids if u]
    require(not known or len(known) == n, "partial GPU UUID evidence")
    require(len(set(known)) == len(known), "duplicate visible GPU UUID")
    # Some ROCm PyTorch builds expose no UUID. The exact HIP PCI mapping
    # is mandatory independently of UUID availability.


def trial_result(records, trial, c):
    n = c["ranks"]
    valid_config(c)
    require(type(trial) is int and 0 <= trial < c["warmup"] + c["iters"], "invalid trial index")
    require(isinstance(records, list) and len(records) == n, "incomplete rank results")
    failures, durations = [], []
    for rank, record in enumerate(records):
        require(isinstance(record, dict) and set(record) ==
                {"rank", "trial", "seconds", "wrong", "nonfinite", "first"}
                and type(record["rank"]) is int and type(record["trial"]) is int
                and record["rank"] == rank and record["trial"] == trial,
                "rank or trial sequence mismatch")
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
    valid_config(c)
    require(isinstance(results, list) and len(results) == c["warmup"] + c["iters"],
            "incomplete trial sequence")
    rates = []
    for i, r in enumerate(results):
        require(isinstance(r, dict) and set(r) == {"trial", "warmup", "rank_seconds",
                "slowest_seconds", "algobw_gib_s", "busbw_gib_s", "verified_ranks", "wrong"}
                and all(type(r[k]) is int for k in ("trial", "verified_ranks", "wrong"))
                and type(r["warmup"]) is bool and r["trial"] == i
                and r["verified_ranks"] == c["ranks"] and r["wrong"] == 0
                and r["warmup"] == (i < c["warmup"]),
                "incomplete verification")
        if not r["warmup"]:
            rates.append(r["busbw_gib_s"])
    require(len(rates) == c["iters"] and all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in rates),
            "invalid measured samples")
    return {"min_busbw_gib_s": min(rates), "median_busbw_gib_s": statistics.median(rates),
            "max_busbw_gib_s": max(rates)}
