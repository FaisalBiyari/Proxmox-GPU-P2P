#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run reviewed raw HIP benchmark and seal complete numerical evidence.

Run as the dedicated guest user, after the independent root guest identity
check. This is not a privileged hardware verifier or a trusted attestation.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import stat
import statistics
import subprocess
import sys
import time

MIB = 1 << 20
GIB = 1 << 30
MAX_LOG = 16 * MIB
MAX_BINARY = 512 * MIB
MODES = ("hipMemcpyPeerAsync", "SM-store", "SM-load")
VISIBILITY = ("HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES",
              "GPU_DEVICE_ORDINAL", "HSA_OVERRIDE_GFX_VERSION")
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]")
NUMBER = r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
DIGEST = re.compile(r"[0-9a-f]{64}")
DEFAULT_SEED = 0x5a31b791


class Refuse(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Refuse(reason)


def bounded(lo, hi):
    def parse(value):
        if not re.fullmatch(r"[0-9]{1,10}", value) or not lo <= int(value) <= hi:
            raise argparse.ArgumentTypeError(f"expected integer {lo}..{hi}")
        return int(value)
    return parse


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--sha256", required=True, help="independently recorded host manifest SHA-256")
    p.add_argument("--binary", type=Path, required=True, help="reviewed local HIP ELF executable")
    p.add_argument("--binary-sha256", required=True, help="independently recorded executable SHA-256")
    p.add_argument("--log-dir", type=Path, required=True, help="fresh private empty directory (mktemp -d)")
    p.add_argument("--size-mib", default=512, type=bounded(1, 1024))
    p.add_argument("--iters", default=3, type=bounded(1, 10))
    p.add_argument("--warmup", default=1, type=bounded(0, 5))
    p.add_argument("--seed", default=DEFAULT_SEED, type=bounded(0, 0xffffffff))
    return p


def verifier():
    path = Path(__file__).resolve().with_name("verify-identity.py")
    spec = importlib.util.spec_from_file_location("peer3_guest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def config(args, manifest):
    c = {"bdfs": [g["bdf"] for g in manifest["gpus"]],
         **{k: getattr(args, k) for k in ("size_mib", "iters", "warmup", "seed")}}
    validate_config(c)
    return c


def validate_config(c):
    require(isinstance(c, dict) and set(c) == {"bdfs", "size_mib", "iters", "warmup", "seed"},
            "invalid benchmark configuration")
    bdfs = c["bdfs"]
    require(isinstance(bdfs, list) and 2 <= len(bdfs) <= 8
            and all(isinstance(b, str) and BDF.fullmatch(b) for b in bdfs)
            and len(set(bdfs)) == len(bdfs), "invalid reviewed PCI identity set")
    for k, lo, hi in (("size_mib", 1, 1024), ("iters", 1, 10), ("warmup", 0, 5),
                      ("seed", 0, 0xffffffff)):
        require(type(c[k]) is int and lo <= c[k] <= hi, f"invalid {k}")


def finite_number(value):
    require(re.fullmatch(NUMBER, value) is not None, "invalid numerical evidence")
    x = float(value)
    require(math.isfinite(x) and x > 0, "nonpositive or nonfinite numerical evidence")
    return x


def close(a, b):
    return math.isclose(a, b, rel_tol=1e-12, abs_tol=0.0)


def audit_log(raw, c):
    """Strict ordered replay of the shared C++ v2 evidence contract."""
    validate_config(c)
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_LOG and raw.endswith(b"\n"),
            "incomplete/oversized raw peer log")
    require(all(x == 10 or 32 <= x <= 126 for x in raw), "nonprintable raw peer log")
    lines = iter(raw.decode("ascii").splitlines())
    def take(label):
        line = next(lines, None)
        require(line is not None and len(line) <= 4096, f"missing/oversized {label}")
        return line
    def exact(want):
        require(take("expected record") == want, "raw peer log sequence or record mismatch")
    exact("PEER3 EVIDENCE v2")
    versions = re.fullmatch(r"HIP runtime=([1-9][0-9]{0,9}) driver=([1-9][0-9]{0,9})",
                            take("HIP runtime"))
    require(versions is not None, "invalid HIP runtime identity")
    n = len(c["bdfs"])
    devices = []
    for i in range(n):
        match = re.fullmatch(rf"GPU {i} pci=([^ ]+) name=(.+) arch=([^ ]+) VRAM_bytes=([1-9][0-9]{{0,19}})",
                             take("GPU record"))
        require(match is not None and BDF.fullmatch(match[1]) and int(match[4]) < 2**64,
                "invalid HIP PCI/device identity")
        devices.append({"ordinal": i, "bdf": match[1], "name": match[2],
                        "arch": match[3], "vram_bytes": int(match[4])})
    observed = [d["bdf"] for d in devices]
    require(len(set(observed)) == n and set(observed) == set(c["bdfs"]),
            "raw HIP PCI inventory differs from reviewed manifest")
    exact(f"CONFIG devices={n} size_MiB={c['size_mib']} warmup={c['warmup']} "
          f"iters={c['iters']} seed={c['seed']} timing=host_enqueue_to_stream_completion "
          "verification=full_owner_local_CPU_readback")
    size = c["size_mib"] * MIB
    verified = timed = 0
    for a in range(n):
        for b in range(n):
            if a == b:
                continue
            for m, mode in enumerate(MODES):
                rates = []
                for i in range(c["warmup"] + c["iters"]):
                    warm = i < c["warmup"]
                    label = f"pair={a}->{b} mode={mode} trial={i} phase={'warmup' if warm else 'timed'}"
                    slot = (((a*8+b)*3+m)*16+i)
                    seed = (c["seed"] + slot*0x9e3779b1) & 0xffffffff
                    exact(f"START {label} seed={seed}")
                    prefix = (f"VERIFIED {label} bytes={size} payload_words={size//4} "
                              "guard_words_per_buffer=2048 wrong=0 seconds=")
                    match = re.fullmatch(re.escape(prefix) + f"({NUMBER}) GiB/s=({NUMBER})",
                                         take("verified transfer"))
                    require(match is not None, "invalid or missing fully verified transfer")
                    seconds, rate = map(finite_number, match.groups())
                    require(close(rate, size/GIB/seconds), "inconsistent transfer bandwidth")
                    verified += 1
                    if not warm:
                        rates.append(rate)
                        timed += 1
                prefix = f"SUMMARY pair={a}->{b} mode={mode} timed={c['iters']} min_GiB/s="
                summary = re.fullmatch(re.escape(prefix) +
                                       f"({NUMBER}) median_GiB/s=({NUMBER}) max_GiB/s=({NUMBER})",
                                       take("mode summary"))
                require(summary is not None, "missing or invalid pair/mode summary")
                want = (min(rates), statistics.median(rates), max(rates))
                require(all(close(finite_number(x), y) for x, y in zip(summary.groups(), want)),
                        "inconsistent pair/mode summary")
    pairs = n*(n-1)
    exact(f"PEER3: PASS pairs={pairs} verified_transfers={verified} timed_transfers={timed} wrong=0")
    require(next(lines, None) is None, "unexpected evidence after final PASS")
    return {"devices": devices, "hip_runtime": int(versions[1]), "hip_driver": int(versions[2]),
            "pairs": pairs, "verified_transfers": verified, "timed_transfers": timed, "wrong": 0}


def private_dir(path, uid):
    require(path.is_absolute() and path.resolve(strict=True) == path,
            "evidence directory must be canonical absolute")
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid
            and stat.S_IMODE(info.st_mode) == 0o700, "evidence directory must be owned and private (0700)")
    for parent in path.parents:
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, uid)
                and (not info.st_mode & 0o022 or info.st_uid == 0 and info.st_mode & stat.S_ISVTX),
                "unsafe evidence directory ancestry")
    require(not any(path.iterdir()), "evidence directory must be empty; never reuse a run")
    return path


def snapshot(fd):
    info = os.fstat(fd)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def binary_digest(fd):
    before = snapshot(fd)
    require(4 <= before[2] <= MAX_BINARY, "invalid reviewed executable size")
    digest = hashlib.sha256()
    offset = 0
    while offset < before[2]:
        block = os.pread(fd, min(MIB, before[2]-offset), offset)
        require(bool(block), "short reviewed executable read")
        digest.update(block)
        offset += len(block)
    require(snapshot(fd) == before, "reviewed executable changed while hashing")
    return digest.hexdigest()


def open_binary(path, uid, expected):
    require(isinstance(expected, str) and DIGEST.fullmatch(expected), "invalid binary SHA-256")
    require(path.is_absolute() and path.resolve(strict=True) == path,
            "reviewed executable path must be canonical absolute")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid in (0, uid)
                and not info.st_mode & 0o7022 and info.st_mode & 0o111
                and os.pread(fd, 4, 0) == b"\x7fELF",
                "reviewed binary must be a trusted executable ELF regular file")
        require(binary_digest(fd) == expected, "binary SHA-256 differs from reviewed digest")
        return fd
    except BaseException:
        os.close(fd)
        raise


def new_file(path):
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def read_log(fd):
    info = os.fstat(fd)
    require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= MAX_LOG, "invalid raw log size/mode")
    before = snapshot(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    left = info.st_size
    while left:
        raw = os.read(fd, min(MIB, left))
        require(bool(raw), "short raw log read")
        chunks.append(raw)
        left -= len(raw)
    require(snapshot(fd) == before, "raw log changed while reading")
    return b"".join(chunks)


def write_receipt(path, value):
    # Serialize first. Publish without overwriting a previous receipt.
    raw = (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    fd = new_file(path)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def run_benchmark(argv, **kwargs):
    # Unlike subprocess.run's exception path, do not automatically send
    # SIGKILL to a potentially kernel-blocked GPU process on interruption.
    kwargs.pop("check")
    process = subprocess.Popen(argv, **kwargs)
    return subprocess.CompletedProcess(argv, process.wait())


def invoke(args, guest, *, uid, runner=run_benchmark, env=None):
    require(uid != 0, "run raw peer benchmark as the dedicated unprivileged guest user")
    directory = private_dir(args.log_dir, uid)
    manifest = guest.read_manifest(args.manifest, args.sha256, guest.compiler())
    c = config(args, manifest)
    boot = guest.boot_id()
    env = os.environ.copy() if env is None else dict(env)
    visibility = {k: env.get(k) for k in VISIBILITY}
    require(all(v is None or isinstance(v, str) and len(v) <= 4096 and
                (not v or v.isprintable()) for v in visibility.values()), "invalid GPU visibility metadata")
    fd = open_binary(args.binary, uid, args.binary_sha256)
    try:
        initial = snapshot(fd)
        argv = [str(args.binary), "--devices", str(len(c["bdfs"])), "--expected-bdfs", ",".join(c["bdfs"]),
                "--size-mib", str(c["size_mib"]), "--iters", str(c["iters"]),
                "--warmup", str(c["warmup"]), "--seed", str(c["seed"])]
        logpath = directory / "peer3.log"
        logfd = new_file(logpath)
        try:
            started = datetime.now(timezone.utc).isoformat()
            clock = time.monotonic()
            # Execute the descriptor we hashed, not a second path lookup.
            # No automatic timeout, kill, retry, GPU reset or recovery.
            print(f"Recording raw peer log: {logpath}", flush=True)
            result = runner(argv, executable=f"/proc/self/fd/{fd}", pass_fds=(fd,),
                            stdout=logfd, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=env, check=False)
            elapsed = time.monotonic() - clock
            os.fsync(logfd)
            require(result.returncode == 0, "peer3 exited nonzero; retain partial log, stop qualification")
            require(snapshot(fd) == initial and binary_digest(fd) == args.binary_sha256,
                    "reviewed executable changed during run")
            require(guest.boot_id() == boot and
                    guest.read_manifest(args.manifest, args.sha256, guest.compiler()) == manifest,
                    "guest boot or reviewed manifest changed during run")
            raw = read_log(logfd)
            require(logpath.stat(follow_symlinks=False).st_ino == os.fstat(logfd).st_ino and
                    logpath.stat(follow_symlinks=False).st_dev == os.fstat(logfd).st_dev,
                    "raw evidence path replaced")
            counts = audit_log(raw, c)
            require(guest.boot_id() == boot, "guest boot changed before evidence publication")
            receipt = {"version": 2, "kind": "raw-hip-peer-matrix", "manifest_sha256": args.sha256,
                       "vmid": manifest["vmid"], "boot_id": boot, "binary_sha256": args.binary_sha256,
                       "log_sha256": hashlib.sha256(raw).hexdigest(), "log_dir": str(directory),
                       "argv": argv, "config": c, "visibility": visibility, "started_utc": started,
                       "finished_utc": datetime.now(timezone.utc).isoformat(),
                       "elapsed_seconds": elapsed, "exit_code": 0, "results": counts,
                       "physical_route": "NOT_VERIFIED"}
            write_receipt(directory / "peer3-evidence.json", receipt)
            return receipt
        finally:
            os.close(logfd)
    finally:
        os.close(fd)


def main():
    args = parser().parse_args()
    os.umask(0o077)
    invoke(args, verifier(), uid=os.geteuid())
    print("PEER3 EVIDENCE PASS: reviewed manifest, binary, boot and complete numerical log")
    print("Physical routing and runtime recovery are NOT verified.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as exc:
        print(f"peer3-run: REFUSE: {exc}", file=sys.stderr)
        sys.exit(1)
