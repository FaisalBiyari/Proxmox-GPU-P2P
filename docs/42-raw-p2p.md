# 42 · Raw HIP peer validation

Run only after host bundle verification, firmware PASS and guest identity
checks. Stop all other GPU workloads; use a trusted dedicated host/VM
with out-of-band recovery access. Wrong peer mappings can corrupt memory
or wedge hardware. Guards cannot detect arbitrary DMA outside the allocations.

## Build and run

In the guest with the matching AMD ROCm/HIP toolchain:

```sh
hipcc -std=c++17 -O2 scripts/peer3.cu -o peer3
./peer3 --help
```

Build for the actual GPU architecture; e.g. --offload-arch=gfx1030 for
a confirmed compatible device. Do not change drivers or override an
architecture solely for this test. The raw executable now requires both
--devices (2–8) and --expected-bdfs (comma-separated full reviewed PCI
addresses). It verifies the exact PCI set before any peer-access query
or allocation, then rechecks the ordinal-to-BDF mapping around every
pair. HIP ordinals need not match firmware order, but they must remain
stable within a run. Case and zero-extended domain spelling are
normalized; missing/duplicate/malformed/foreign addresses are refused.
This does not make a live device mapping atomic or authorize hotplug.
Every directed pair must support peer access; no skips are accepted.

For guest qualification use the manifest-bound runner as the same
unprivileged user that will run the workload. First independently review
and record the candidate binary SHA-256 (after the reviewed build), and
obtain HOST_MANIFEST_SHA256 from the reviewed host bundle, not by hashing
an untrusted guest copy. Set MANIFEST to its reviewed guest-local path,
PEER3_BINARY to the canonical absolute path of the reviewed executable,
and PEER3_SHA256 to its recorded digest. Complete the root guest identity
check in [41-guest-identity.md](41-guest-identity.md) for this boot first.

```bash
umask 077
RUN_DIR=$(mktemp -d)
python3 -I scripts/peer3-run.py --manifest "$MANIFEST" \
  --sha256 "$HOST_MANIFEST_SHA256" --binary "$PEER3_BINARY" \
  --binary-sha256 "$PEER3_SHA256" --log-dir "$RUN_DIR" \
  --size-mib 1 --iters 1 --warmup 0
```

Only after exit 0 and PEER3 EVIDENCE PASS, create a NEW private directory
and repeat with --size-mib 512 --iters 3 --warmup 1, then a second
reviewed seed. The runner derives the count and expected PCI set from
the validated manifest, verifies the binary hash, executes the verified
ELF descriptor without a second pathname lookup, records combined output
in peer3.log and checks the full ordered v2 log. Inspect progress from a
separate terminal with tail -f on that private log. It does not impose
a timeout or force-kill/retry a blocked benchmark. An interrupted run
may leave a process active: keep GPUs idle and recover offline. No success
receipt is published after a detected failure. For a valid run it writes
peer3-evidence.json, containing manifest, boot, binary and log digests,
parameters, GPU identities, counters and visibility metadata. Preserve
these privately along with independent guest identity reports before and
after the run; compare the same boot and PCI/KFD identities. A receipt
is not attestation against root/the workload UID or a malicious binary.

Direct CLI use with a manually reviewed --expected-bdfs set is available
for non-guest baselines, but does not produce a manifest-bound receipt.
Do not use PCI addresses from another machine. The older count-only CLI
and v1 log format are intentionally refused for updated qualification. Defaults: 512 MiB payload, 3 measured
iterations, 1 warmup. Bounds: 1–1024 MiB, 1–10 measured iterations,
0–5 warmups. --seed DECIMAL varies the deterministic 32-bit seed.
One source and one destination allocation per pair; 8 KiB guard space
per allocation. CPU readback uses bounded 4 MiB chunks.

## Numerical contract

| Mode | Operation |
|---|---|
| hipMemcpyPeerAsync | HIP peer-copy API on the source-owned stream |
| SM-store | Kernel on A reads local source, writes remote B |
| SM-load | Kernel on B reads remote A, writes local destination |

Both directions of peer access are enabled and checked. Each trial has
a distinct deterministic seed derived from pair, mode and trial. The GPU
initializes the source pattern, destination complement (guaranteed wrong
at every payload index), and buffer-specific prefix/suffix guards.
The CPU oracle compares every word via owner-local device-to-host readback
before transfer. Afterward it checks the complete destination against the
expected source pattern, the unchanged source and both guard regions.
No sampling, checksum-only acceptance, remote verifier or atomic stamp.
A 512 MiB payload contains 134,217,728 32-bit words per buffer plus 2,048
guard words. A mismatch reports pair, mode, trial, before/after phase,
buffer, mismatch count and first bad word/region/values, and fails closed.
Every HIP operation and normal cleanup is checked. Either stream may
access both allocations, so both drains must succeed before freeing any
allocation, destroying streams, or disabling owned peer mappings. An
earlier failed operational HIP call also makes completion uncertain, even
if later drains return success. Stop at the first cleanup failure, abandon
remaining resources, and exit nonzero; the destructor does not retry a
failed destructive sequence. Partial construction tracks only successfully
created resources and preserves the original exception. Process exit is
not proof that the runtime or device recovered. No GPU reset or driver
rebinding is attempted.

## Performance

Timing is monotonic host wall time from enqueue through stream completion,
excluding allocation, initialization and readback. Report payload GiB/s
(bytes / seconds / 2^30) and min/median/max of measured trials. Warmups
are validated too. Four GPUs at default settings execute 144 verified
transfers, 108 measured, requiring about 288 GiB of owner-local readback
plus guards. This is a correctness-first test, not sustained back-to-back
throughput; total run time will be substantially longer than earlier tests.

The HIP peer-copy API does not establish use of a specific SDMA engine
or physical route. Kernel modes issue peer loads/stores, but correctness
alone does not prove switch-local routing. Confirm identity and ACS state,
compare with measured redirected and bare-metal baselines on the same
hardware, and use ROCm profiling/PCIe counters where available. There is
no universal performance threshold. Report each mode separately.

## Acceptance

Require runner exit status 0, PEER3 EVIDENCE PASS, fresh v2 receipt and
log SHA-256, no FAIL, every VERIFIED line with wrong=0, and final
PEER3: PASS with the expected counts. The independent parser requires
exact sequence, parameters, seed, payload/guard sizes, complete counters
and consistent timing/rate and min/median/max. Round-trip numeric output
avoids rounding ambiguity; any unexpected log records require review
rather than editing the log. The expected counts are:

- pairs = N × (N−1)
- verified_transfers = pairs × 3 × (warmup + iters)
- timed_transfers = pairs × 3 × iters

Any mismatch, missing PASS, HIP error, unavailable pair, cleanup failure
or external timeout is a failed qualification. A stuck process may not
be killable while blocked in the kernel; stop qualification and recover
offline, never start another GPU workload or force PCI removal/reset.
Numerical PASS applies only to tested buffers, paths and parameters;
it does not establish collective correctness or hardware isolation.

## CI

CPU tests compile the shared oracle and orchestration under undefined-
behavior sanitization with injected transfer faults and the actual shared
cleanup gate (both drain failures, each of six release failures, prior
runtime uncertainty, and normal operation order). The same CPU job
cross-checks logs emitted by the actual shared C++ CPU harness against
the independent Python audit (not hardware evidence). Python tests cover
manifest and binary binding, descriptor execution, full matrix replay,
malformed logs, stale boot and artifact mutation. A separate job
compiles/links the actual HIP kernels for gfx1030 using the Ubuntu
distribution toolchain and checks CLI behavior without GPUs. CI does not
exercise physical peer transfers or measure bandwidth. Actual GPU/ROCm
qualification is required.
