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
the key or initializing GPUs. It does not validate vLLM's installed CLI,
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
vLLM directly. It never falls back to a system executable. The process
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

In another terminal as the serving user, once startup has completed:

```bash
python3 -I examples/vllm-api-check.py --api-key-file "$KEY"
```

Use the same explicit --port and --served-model-name if changed. This
uses a direct HTTP connection to 127.0.0.1, no HTTP proxy or redirect,
and checks that /v1/models returns 401 without a key, 401 with an
incorrect key and 200 with the expected model ID using the reviewed key.
It prints no authorization header or response body. Require exit zero
and VLLM API CHECK PASS. A successful process launch alone is not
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
synthetic fixtures. The deployed ROCm/vLLM runtime, actual endpoints,
GPU communication and remote gateway policy still need physical
qualification.
