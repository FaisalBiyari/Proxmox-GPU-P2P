#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Local-only, authenticated single-node TP4 vLLM launcher.

The adjacent shell wrapper activates the reviewed ROCm virtual environment.
This module builds an explicit argv, checks the runtime, and execs vLLM.
No background process, PID file, automatic restart, or hardware mutation.
"""
import argparse
import importlib.util
from decimal import Decimal
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

TOKEN = re.compile(rb"[A-Za-z0-9_-]{32,128}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}")
TP = 4

_identity_spec = importlib.util.spec_from_file_location(
    "serve_identity", Path(__file__).resolve().with_name("serve_identity.py"))
identity = importlib.util.module_from_spec(_identity_spec)
_identity_spec.loader.exec_module(identity)
RUNTIME_CHECK = """
import torch
import torch.distributed as dist
if not torch.version.hip or not torch.cuda.is_available():
    raise SystemExit("AMD ROCm PyTorch with accessible GPUs required")
if torch.cuda.device_count() != 4:
    raise SystemExit("exactly four visible GPUs required")
if not dist.is_available() or not dist.is_nccl_available():
    raise SystemExit("RCCL (PyTorch nccl backend) required")
print("ROCm runtime preflight: four visible GPUs; RCCL backend available")
"""


class Refuse(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise Refuse(message)


def integer(lo, hi):
    def parse(s):
        if not re.fullmatch(r"[0-9]{1,9}", s) or not lo <= int(s) <= hi:
            raise argparse.ArgumentTypeError(f"expected decimal integer {lo}..{hi}")
        return int(s)
    return parse


def utilization(s):
    if not re.fullmatch(r"0\.[0-9]{1,3}", s) or not Decimal("0") < Decimal(s) < Decimal("1"):
        raise argparse.ArgumentTypeError("GPU memory utilization must be a decimal between 0 and 1")
    return s


def model_name(s):
    if not NAME.fullmatch(s):
        raise argparse.ArgumentTypeError("invalid served model name")
    return s


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--model", required=True, type=Path, help="reviewed local model directory")
    p.add_argument("--api-key-file", required=True, type=Path, help="private 0600 token file")
    p.add_argument("--served-model-name", default="p2p-model", type=model_name)
    p.add_argument("--port", default=8000, type=integer(1024, 65535))
    p.add_argument("--max-model-len", default=131072, type=integer(1, 1048576))
    p.add_argument("--gpu-memory-utilization", default="0.90", type=utilization)
    p.add_argument("--dtype", default="float16", choices=("float16", "bfloat16"))
    p.add_argument("--trust-reviewed-model-code", action="store_true",
                   help="explicitly allow reviewed local model Python code (not sandboxed)")
    p.add_argument("--plan", action="store_true", help="validate files and show argv without GPU preflight or launch")
    return p


def private_key(path, uid):
    require(path.is_absolute() and ".." not in path.parts,
            "API key file must use an absolute path without parent traversal")
    # A private file in an untrusted writable directory can be replaced.
    for parent in path.parents:
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, uid)
                and (not info.st_mode & 0o022 or
                     (info.st_uid == 0 and info.st_mode & stat.S_ISVTX)),
                "API key parent directory is unsafe")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 32 <= info.st_size <= 129,
                "API key must be a private, owned, single-link regular file (0600)")
        raw = f.read(130)
        after = os.fstat(f.fileno())
        require(len(raw) == info.st_size and
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                "API key file changed while reading")
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    require(TOKEN.fullmatch(raw), "API key must be one 32..128 character base64url/hex token")
    return raw.decode("ascii")


def trusted_directory(path, uid, *, ancestor=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, uid)
            and (not info.st_mode & 0o022 or
                 (ancestor and info.st_uid == 0 and info.st_mode & stat.S_ISVTX)),
            "unsafe directory ownership, write permissions or symlink")


def trusted_ancestry(path, uid):
    require(path.is_absolute() and ".." not in path.parts,
            "require an absolute local path without parent traversal")
    for parent in reversed(path.parents):
        trusted_directory(parent, uid, ancestor=True)


def trusted_regular(path, uid, *, executable=False):
    trusted_ancestry(path, uid)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid in (0, uid)
            and not info.st_mode & (0o022 | stat.S_ISUID | stat.S_ISGID),
            "unsafe regular file ownership, mode or symlink")
    if executable:
        require(info.st_mode & 0o111 and os.access(path, os.X_OK),
                "reviewed executable is not executable")
    return info


def trusted_python(path, uid):
    # Normal venvs use a symlink to a system Python. Validate each link
    # and its ancestry, not merely the final resolved executable.
    for _ in range(16):
        trusted_ancestry(path, uid)
        info = path.lstat()
        if not stat.S_ISLNK(info.st_mode):
            trusted_regular(path, uid, executable=True)
            return
        require(info.st_uid in (0, uid), "untrusted Python interpreter symlink")
        target = Path(os.readlink(path))
        # Do not normalize away a potentially symlinked parent.
        path = target if target.is_absolute() else path.parent / target
    raise Refuse("Python interpreter symlink chain exceeds bound")


def validate_venv(venv, uid):
    require(uid != 0, "run as a dedicated unprivileged guest user, never root")
    try:
        trusted_ancestry(venv, uid)
        trusted_directory(venv, uid)
        trusted_directory(venv / "bin", uid)
        trusted_regular(venv / "pyvenv.cfg", uid)
        trusted_regular(venv / "bin/activate", uid)
        trusted_python(venv / "bin/python", uid)
        trusted_regular(venv / "bin/vllm", uid, executable=True)
    except OSError as exc:
        raise Refuse("incomplete or inaccessible reviewed virtual environment") from exc
    return venv / "bin/vllm"


def local_model(path, uid=None):
    if uid is None:
        uid = os.geteuid()
    require(path.is_absolute() and ".." not in path.parts,
            "model must be an absolute local directory, not a Hub ID")
    trusted_ancestry(path, uid)
    trusted_directory(path, uid)
    pending = [(path, 0)]
    count = 0
    config_present = weights_present = False
    while pending:
        directory, depth = pending.pop()
        require(depth <= 32, "model directory exceeds depth bound")
        with os.scandir(directory) as entries:
            for entry in entries:
                count += 1
                require(count <= 100000, "model directory exceeds entry bound")
                item = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    trusted_directory(item, uid)
                    pending.append((item, depth + 1))
                else:
                    # Reject symlinks (including cache blob links), special
                    # files and foreign-writable content anywhere in the tree.
                    info = trusted_regular(item, uid)
                    if depth == 0 and item.name == "config.json":
                        config_present = info.st_size > 0
                    if depth == 0 and item.suffix == ".safetensors":
                        require(info.st_size > 0, "empty safetensors weight file")
                        weights_present = True
    require(config_present and weights_present,
            "local model config.json and safetensors weights required")
    return path


def reject_loader_overrides(env):
    require(not env.get("LD_PRELOAD") and not env.get("LD_AUDIT"),
            "LD_PRELOAD and LD_AUDIT are not allowed in this serving example")


def launch(args, venv, env, uid):
    require(uid != 0, "run as a dedicated unprivileged guest user, never root")
    reject_loader_overrides(env)
    exe = validate_venv(venv, uid)
    model = local_model(args.model, uid)
    key = private_key(args.api_key_file, uid)
    require(env.get("NCCL_P2P_DISABLE", "0") == "0",
            "NCCL_P2P_DISABLE conflicts with the P2P qualification example")
    # Trusted activation may set ROCm library paths and performance tuning.
    # Preserve those, but explicitly disable unsafe server modes. Do not
    # accept arbitrary vLLM CLI additions or config-file overrides.
    clean = {k: v for k, v in env.items() if not k.startswith("PYTHON")}
    for name in ("VLLM_API_KEY", "NCCL_DEBUG_FILE", "VLLM_CONFIGURE_LOGGING",
                 "VLLM_LOGGING_CONFIG_PATH", "PYTHONPATH", "PYTHONHOME",
                 "VLLM_TORCH_PROFILER_DIR", "VLLM_RPC_BASE_PATH", "HF_TOKEN",
                 "HUGGING_FACE_HUB_TOKEN"):
        clean.pop(name, None)
    clean.update({
        "PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1",
        "VLLM_SERVER_DEV_MODE": "0", "VLLM_ALLOW_RUNTIME_LORA_UPDATING": "0",
        "VLLM_ALLOW_INSECURE_SERIALIZATION": "0", "VLLM_HOST_IP": "127.0.0.1",
        "VLLM_LOGGING_LEVEL": "INFO", "NCCL_P2P_DISABLE": "0",
        "NCCL_DEBUG": "INFO", "NCCL_DEBUG_SUBSYS": "INIT,GRAPH,P2P,SHM,NET",
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "VLLM_NO_USAGE_STATS": "1",
    })
    # Never transmit the secret via argv; vLLM supports VLLM_API_KEY.
    # The environment remains readable by privileged/same-user processes.
    argv = [str(exe), "serve", str(model),
            "--served-model-name", args.served_model_name,
            "--tensor-parallel-size", str(TP), "--distributed-executor-backend", "mp",
            "--disable-custom-all-reduce", "--dtype", args.dtype,
            "--gpu-memory-utilization", args.gpu_memory_utilization,
            "--max-model-len", str(args.max_model_len), "--load-format", "safetensors",
            "--host", "127.0.0.1", "--port", str(args.port),
            "--disable-fastapi-docs", "--no-enable-log-requests",
            "--allowed-origins", "[]"]
    if args.trust_reviewed_model_code:
        argv.append("--trust-remote-code")
    return argv, clean, key


def preflight(argv, env, python, runner=subprocess.run):
    require("VLLM_API_KEY" not in env, "credential must not be passed to preflight")
    # Confirm the actual installed CLI supports the security options; no
    # silent fallbacks to older flags or an unauthenticated server.
    help_text = runner([argv[0], "serve", "--help=all"], env=env,
                               check=True, timeout=90, capture_output=True, text=True).stdout
    for option in ("--api-key", "--disable-fastapi-docs", "--no-enable-log-requests",
                   "--allowed-origins", "--load-format", "--distributed-executor-backend",
                   "--disable-custom-all-reduce"):
        require(option in help_text, f"installed vLLM CLI missing {option}; review version compatibility")
    # Preflight in a disposable process, before adding the server credential.
    runner([python, "-I", "-c", RUNTIME_CHECK], env=env,
                   check=True, timeout=90)


def main():
    args = parser().parse_args()
    os.umask(0o077)
    venv = Path(sys.prefix)
    require(sys.prefix != sys.base_prefix, "invoke through vllm-tp4-serve.sh with a real venv")
    argv, env, key = launch(args, venv, os.environ, os.geteuid())
    print("Local-only TP4; authenticate API requests and review transport before serving.", flush=True)
    if args.trust_reviewed_model_code:
        print("WARNING: reviewed model Python code may execute with this user's privileges.", flush=True)
    if args.plan:
        import shlex
        print(shlex.join(argv))
        print("API key validated, not printed. Plan only: no GPU/runtime qualification.")
        return 0
    preflight(argv, env, sys.executable)
    # Check structural trust again after preflight and before exec. This is
    # not content hashing or protection against the serving UID/root.
    validate_venv(venv, os.geteuid())
    local_model(args.model, os.geteuid())
    require(private_key(args.api_key_file, os.geteuid()) == key,
            "API key changed during preflight; restart with the reviewed key")
    # execve preserves PID and process start ticks. Give the operator an
    # out-of-band identity rather than trusting a PID discovered from a port.
    print("SERVING_IDENTITY=" + identity.process_identity(os.getpid(), os.geteuid()), flush=True)
    env["VLLM_API_KEY"] = key
    print("Starting vLLM in foreground; startup is not readiness or P2P proof.", flush=True)
    os.execve(argv[0], argv, env)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--check-venv":
            reject_loader_overrides(os.environ)
            validate_venv(Path(sys.argv[2]), os.geteuid())
            sys.exit(0)
        sys.exit(main())
    except (Refuse, identity.Refuse, OSError, ValueError, subprocess.SubprocessError) as exc:
        # Never print environment dictionaries, tokens or file contents.
        message = str(exc) if isinstance(exc, (Refuse, identity.Refuse)) else type(exc).__name__
        print(f"vllm-tp4: REFUSE: {message}", file=sys.stderr)
        sys.exit(1)
