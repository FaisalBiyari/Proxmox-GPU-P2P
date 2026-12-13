# 46 · Secure local TP4 vLLM serving example

Run this example INSIDE the qualified Linux guest, as a dedicated
unprivileged serving user. Complete [40-validation.md](40-validation.md)
first: matching guest PCI identities, raw HIP peer validation, numerical
RCCL qualification and reviewed transport evidence. Stop validation
processes and other GPU workloads before launching vLLM.

This is an example for one trusted single-node, four-GPU workload. It is
not a multi-tenant security boundary, a public API gateway, or a GPU
qualification tool. Use a maintained, reviewed ROCm/vLLM environment
and local model snapshot. Do not run an untrusted virtual environment,
activation script, Python package, plugin, tokenizer, model or native
library. Offline flags and safetensors reduce specific risks but are
not a sandbox and do not prevent arbitrary trusted Python code from
accessing files, credentials or the network.

## Prepare the key and runtime

Create a private API credential as the serving user. The following
creates a NEW file without overwriting an existing one:

```bash
umask 077
install -d -m 0700 "$HOME/.config/p2p-serving"
(
  set -e
  set -o noclobber
  openssl rand -hex 32 > "$HOME/.config/p2p-serving/api.key"
)
```

Keep the token out of shell history, command-line arguments, Git,
logs, chat transcripts and shared files. The launcher requires a
single-link, user-owned 0600 regular file with one base64url/hex token
(32–128 characters) and checks its directory ancestry. The server
receives the secret via VLLM_API_KEY only after preflight. It remains
accessible to sufficiently privileged or same-user processes and may
be inherited by workers. Use a separate OS account for serving, secure
its environment and restrict process inspection/crash dumps. Never
publish unreviewed diagnostics. Rotate by replacing the private
credential deliberately and restarting the supervised server; coordinate
clients/proxy separately.

Set the reviewed venv and model paths (not Hub IDs):

```bash
VENV=/absolute/path/to/rocm-vllm-venv
MODEL=/absolute/path/to/local-model
KEY="$HOME/.config/p2p-serving/api.key"
bash examples/vllm-tp4-serve.sh --venv "$VENV" \
  --model "$MODEL" --api-key-file "$KEY" --plan
```

The plan validates the selected paths, key and options without printing
the key or initializing GPUs. Use canonical absolute paths without
symlinked directory components or parent traversal. The wrapper checks
the venv directory, pyvenv.cfg, activation script, Python interpreter
(including its bounded trusted symlink chain) and vLLM executable before
sourcing activation. The model tree must consist of reviewed regular files
and directories owned by the serving UID or root and not group/world
writable; symlinks, special files and empty top-level safetensors files
are refused. Materialize a reviewed Hugging Face cache snapshot as regular
files if necessary; do not weaken the checks to follow cache blob links.
The scan is bounded to 100,000 entries and 32 directory levels. This is a
structural trust check, not a cryptographic verification of model weights,
Python packages, executable contents or shard completeness. Independently
review and hash the exact model/runtime before deployment. Do not modify
them during startup or serving. It does not validate vLLM's installed CLI,
GPU runtime or model compatibility. The actual launch checks supported
CLI options and verifies AMD ROCm PyTorch, exactly four visible GPUs and
availability of the RCCL backend. Verify these are the same four PCI
devices qualified earlier; the launcher does not itself establish their
physical identity. A CLI mismatch, activation failure or preflight
failure is a refusal, not a reason to silently remove security flags.

## Start and supervise

```bash
bash examples/vllm-tp4-serve.sh --venv "$VENV" \
  --model "$MODEL" --api-key-file "$KEY"
```

The wrapper uses the reviewed venv activation to retain its ROCm library
paths and performance settings, and execs the selected interpreter and
vLLM directly. LD_PRELOAD and LD_AUDIT are refused before and after
activation. Inherited PYTHON* overrides are removed for the child
process; user-site imports and unsafe path prepending are disabled.
Reviewed LD_LIBRARY_PATH, GPU visibility and RCCL tuning are retained.
Start from a trusted shell/environment: these checks cannot undo code
already executed during shell/Python initialization or trusted activation.
Paths and the key are checked again after runtime preflight. It never falls back to a system executable. The process
stays in the foreground, so startup failures and exit status are visible.
Use a reviewed guest service supervisor (e.g. a dedicated systemd service
running as the serving user, with KillMode=control-group, Restart=no and
private logs) for unattended operation. Do not use a stale PID file,
nohup/setsid, kill by recorded PID or automatic restart on a GPU failure.
Run only one server for this GPU set. Stop using Ctrl-C in the foreground
or the supervisor's stop operation and confirm all workers/GPU workloads
have exited before running validation again. A kernel-blocked worker
may require offline recovery; do not force a PCI reset or rescan.

The example preserves the original workload defaults:

| Parameter | Default |
|---|---|
| Tensor parallelism | 4 |
| Collective backend | Plain RCCL; disable custom all-reduce |
| Distributed executor | Local multiprocessing |
| Dtype | float16 |
| GPU memory utilization | 0.90 |
| Maximum model length | 131072 |
| Served model name | p2p-model |
| HTTP port | 8000 |

Explicit options allow --dtype bfloat16, --max-model-len, --gpu-memory-utilization,
--served-model-name and --port. Select values appropriate to the actual
model/VRAM. The original high context and utilization settings are not
universal sizing recommendations. Preserve other reviewed RCCL tuning
and GPU visibility environment settings; the launcher requires P2P not
disabled, enables INFO transport logs and does not force NCCL algorithm
or protocol. Do not use vLLM custom AR/QuickReduce solely to improve
performance when guest AtomicOps routing is unqualified.

Weights must be local safetensors. Hugging Face/Transformers offline mode
and telemetry opt-outs are set. Remote model code trust is OFF unless
--trust-reviewed-model-code is explicitly supplied after reviewing and
pinning the local code. That flag enables vLLM's --trust-remote-code;
it does not sandbox code. The launcher does not permit arbitrary extra
vLLM flags, user-supplied configuration files, external listeners or
runtime LoRA updates. Development mode and insecure serialization are
explicitly disabled; request logging and FastAPI docs are disabled and
browser cross-origin access is not enabled. An inherited environment or
a locally modified vLLM build is still trusted, not sandboxed.

## Verify before allowing clients

In the trusted launch console or private supervisor log, record the
SERVING_IDENTITY value printed immediately before foreground exec. It
contains the current Linux boot ID, PID and process start ticks; it is
not the API key. In another terminal as the same serving user, once
startup has completed, set SERVER_IDENTITY to that exact recorded value:

```bash
python3 -I examples/vllm-api-check.py --api-key-file "$KEY" \
  --server-identity "$SERVER_IDENTITY"
```

Use a fresh identity after each launch/reboot. Do not derive the expected
identity by looking up whichever process happens to listen on the port.
The checker validates all four Linux UIDs, boot and PID start ticks,
and the network namespace. On each connection it inspects the exact
reverse IPv4 TCP tuple in procfs, requires an established socket inode
owned by the expected process, then rechecks that tuple and identity
before sending any HTTP bytes. It never automatically reconnects after
checking the socket. An unaccepted socket is given a bounded wait;
missing/inaccessible procfs evidence or a different owner is a refusal.
If the installed vLLM version delegates HTTP serving to another process,
this foreground identity may not own the accepted socket. Treat that
as NOT QUALIFIED; review the actual supervisor/process architecture
before adopting a separately trusted identity protocol. Do not use a
port-discovered PID or turn off verification to make the probe pass.

Use the same explicit --port and --served-model-name if changed. This
uses a direct HTTP connection to 127.0.0.1, no HTTP proxy or redirect,
and checks that /v1/models returns 401 without a key, 401 with an
incorrect key and 200 with the expected model ID using the reviewed key.
It rejects duplicate/nonfinite model response JSON and prints no
authorization header or response body. Require exit zero and VLLM API
CHECK PASS. Socket ownership is not cryptographic peer authentication;
a privileged actor, trusted process sharing descriptors or compromised
serving UID is outside the trust boundary. This probe does not establish
that subsequent client connections are authenticated to the same process. A successful process launch alone is not
readiness; the check is not inference validation or proof of P2P.

Keep the listener private. vLLM API-key authentication covers only
certain routes; other sensitive or inference endpoints can remain
unauthenticated. A loopback bind is not isolation from other local
processes. Never expose the entire backend via a tunnel, port-forward
or reverse proxy. For remote clients (including a trusted LAN), use
a separately reviewed TLS reverse proxy or gateway that authenticates
every permitted request, permits only required inference/model-list
routes, blocks all other routes including management/metrics/debug
endpoints, and enforces rate, body-size, concurrency and timeout limits.
Restrict the backend and internal worker ports by guest/network firewall.
Test unauthenticated, invalid-auth, authenticated, disallowed route and
oversized/rate-limited requests from the actual client network before
enabling access. Do not assume CORS, API keys, HTTPS alone, or loopback
behind an unrestricted proxy protect the service.

See upstream [vLLM security guidance](https://docs.vllm.ai/en/latest/usage/security.html)
and the CLI documentation for the installed version. Verify that the
installed build actually honors the authentication and security flags.
This repository does not ship or certify a reverse proxy configuration.

## Validate application performance separately

After authentication passes, submit a small known inference request
through the reviewed authenticated client path and verify output. Review
fresh RCCL initialization and channel logs for the actual serving
communicators; missing, SHM/NET or ambiguous transport evidence is not
qualification. The standalone audit in [44-rccl-validation.md](44-rccl-validation.md)
is designed for its own controlled benchmark receipts, not arbitrary
vLLM logs. Do not claim transport success from a single grep match or
normalized bandwidth. Compare actual decode/TTFT/context results against
the matched qualified baseline. Do not start raw peer or RCCL tests
while vLLM holds the GPUs.

CI tests this launch policy and the authentication-check contract with
synthetic fixtures and real isolated IPv4 loopback HTTP connections,
including refusal to transmit HTTP headers to an unrelated process. The deployed ROCm/vLLM runtime, actual endpoints,
GPU communication and remote gateway policy still need physical
qualification.
