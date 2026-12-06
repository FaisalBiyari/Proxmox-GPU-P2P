# 40 · Validation ladder — each rung gates the next

1. **Firmware decisions** (host, after `qm start`)
   In a fresh per-VM firmware debug log, require `PCI: P2P PASS:` and no
   `P2P REFUSE` or `P2P DISABLED`. Compare every fixed BAR and bridge
   window to the reviewed profile. Missing or mismatched values = stop.

2. **Kernel agreement** (guest)
   `scripts/verify-identity.sh <bus:addr ...>` → resource0 == identity,
   amdgpu bound ×N, dmesg free of doorbell/PSP/ring errors.

3. **HSA sees peers** (guest)
   `rocm-smi --showproductname` lists all GPUs; dmesg: `kdb` count 0.

4. **Raw P2P + destination verification** (guest)
   `hipcc -O2 peer3.cu -o peer3 && ./peer3`
   - bandwidth: expect ≥ switch-local class (ours: 10+ GiB/s @32G-BAR AMD)
   - **`wrong=0` on every pair** — non-negotiable; fast-into-nowhere is the
     signature failure of this whole technique.

5. **Collective transport** (guest)
   `NCCL_DEBUG=INFO torchrun --nproc-per-node N rccl-check.py --ranks N`
   → `via P2P/IPC` (not SHM) + busbw near rung-4 numbers.

6. **Application** — your serving/training stack; examples/vllm-tp4-serve.sh
   for the shape of a rollout (transport check inside).

## If a rung fails
→ docs/50-troubleshooting.md (symptom table). Do not "benchmark anyway":
every silent-fallback mode in this stack reports success while slower.

## Operational note
Run validation rungs 4–5 with the GPUs otherwise **idle**: a raw P2P harness
started while a serving stack holds KFD can wedge in `D` state (observed).
Stop the workload, validate, restart — validation is minutes.
