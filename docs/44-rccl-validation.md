# 44 · RCCL all-reduce qualification

Run after the host/guest identity and raw HIP P2P validation steps have
passed. Stop serving/training and other GPU workloads. Use an isolated
single-node guest with console/recovery access; this is not a multi-node
benchmark or a DMA isolation test.

## Launch in the actual ROCm environment

Activate the intended reviewed ROCm PyTorch environment as the dedicated
unprivileged guest user. Both Gloo and the NCCL
backend (RCCL on AMD) must be available. The production benchmark rejects
CPU-only PyTorch and NVIDIA CUDA builds. Use the exact expected visible
GPU count (2–8), one rank per GPU, no worker restarts. Review visibility
and transport-related environment variables before running; the harness
does not override your P2P, protocol or algorithm tuning.

Example for an idle four-GPU VM, using a fresh private directory.
Set HOST_MANIFEST_SHA256 to the independently recorded lowercase SHA-256
of the reviewed host-generated manifest (not a hash of the untrusted
guest copy); set MANIFEST to the actual guest manifest path. Both the
numerical worker and the transport auditor require these arguments.
Use the reviewed source tree with trusted ownership and permissions.

```bash
set -euo pipefail
umask 077
RUN_DIR=$(mktemp -d)
echo "RCCL evidence directory: $RUN_DIR"
torchrun --standalone --nnodes=1 --nproc-per-node=4 --max-restarts=0 \
  scripts/rccl-check.py --ranks 4 --size-mib 1 --iters 2 --warmup 1 \
  --manifest "$MANIFEST" --sha256 "$HOST_MANIFEST_SHA256" \
  --log-dir "$RUN_DIR" 2>&1 | tee "$RUN_DIR/console.log"
python3 scripts/rccl-transport.py --log-dir "$RUN_DIR" \
  --manifest "$MANIFEST" --sha256 "$HOST_MANIFEST_SHA256"
```

For full validation, repeat in a NEW directory with --size-mib 256
--iters 30 --warmup 5 (the defaults). Each run needs its own directory,
owned by the calling user and mode 0700, with trusted ancestry.
Rank logs and receipts must be private 0600 regular files. Do not reuse
old rank logs. Receipt publication checks file and directory sync.
Use the actual expected rank count in both torchrun and --ranks.
The timeout (default 120 s, range 30–600 s) is a process-group timeout,
not a guaranteed deadline for a kernel-blocked driver or process.
Apply an external maintenance deadline appropriate to the host.
An incomplete or externally terminated run is not a PASS. Do not reset
or remove PCI devices to recover a stuck process.

## Numerical contract

The worker verifies the manifest schema and independent host digest
before importing torch. It requires exactly one already-mapped executable
libamdhip64.so (or versioned SONAME) in /proc/self/maps and verifies the
mapped file device/inode. It opens that resident DSO with Linux
[RTLD_NOLOAD](https://man7.org/linux/man-pages/man3/dlopen.3.html), not a
search-path load of a second runtime. It uses the HIP C ABI
(hipGetDeviceCount, hipGetDevice and
[hipDeviceGetPCIBusId](https://rocm.docs.amd.com/projects/HIP/en/latest/reference/hip_runtime_api/modules/initialization_and_version.html))
to compare the complete visible PCI set against the manifest and verify
the rank-local device. Missing, multiple, deleted, differently named or
unrecognized runtime mappings, unavailable symbols, duplicate/foreign
BDFs and failed queries are refusals, not fallback to ordinal-only
qualification. Some ROCm packaging variants may require separate review.

Before any process group, select the local GPU and recheck its mapping.
Before creating the NCCL/RCCL group, all ranks must agree on the exact
manifest identity, ordered HIP PCI map, loaded runtime identity, single
node/world/local size, unique process IDs, current guest boot and
runtime/tuning metadata over CPU Gloo. Each rank rechecks its context
before the collective group and after the numerical run and teardown.
GPU UUIDs must either all be unavailable or all be present and unique
(case insensitive). These checks occur outside timed measurements.
Ordinals or UUIDs alone are insufficient. The transport audit must
match each RCCL rank's reported PCI identity to this pre-collective map,
not just the aggregate PCI set. These are non-atomic observations in a
trusted process, not proof of physical host mapping, runtime integrity
against the workload UID/root, or protection from concurrent hotplug.

The default process group is CPU Gloo, used only for rank metadata,
pre-trial synchronization, timing and mismatch aggregation.
A separate NCCL/RCCL group performs the FP32 SUM all-reduce under test.
There are no rank-local time-boxed loops or early successful exits.

Every rank constructs a deterministic, index-dependent integer-valued
FP32 template with rank-specific contributions. The input is reset
before every warmup and timed collective, with a trial-dependent offset
and alternating sign. No exponential in-place growth occurs. The
maximum absolute partial sum is bounded by 8 × 8192 × 110 = 7,208,960,
below the exact FP32 integer limit (2^24), so an exact comparison is
appropriate for these inputs irrespective of reduction order. This
does not qualify arbitrary floating-point inputs, other dtypes,
operations, ranks or tensor sizes.

The expected tensor is computed on the CPU, independently of RCCL.
After every collective each rank reads back and checks every FP32 word,
counts mismatches and nonfinite results, and reports the first bad
element and expected/actual values. All ranks receive the aggregated
results through the CPU group. Any mismatch, inconsistent rank/trial
sequence, incomplete result, or API failure fails the job. A worker
failure propagates to torchrun; the launcher must exit nonzero.
The numerical receipt is written only after all trials and normal
group teardown. Require torchrun exit 0 as well as the receipt.

## Timing

Each trial begins after GPU input initialization and a CPU barrier.
Measure monotonic host wall time across all_reduce and device
synchronization. Exclude initialization, readback, CPU control
collectives and validation. Report the slowest rank's elapsed time,
not just rank zero's time.

- algobw = payload bytes / slowest rank seconds
- busbw = algobw × 2(N−1)/N (standard normalized all-reduce metric)
- GiB/s = bytes/s / 2^30

The busbw formula is a normalized metric, not a measured PCIe link
counter or proof of ring algorithm selection. All warmups are checked,
but min/median/max use measured trials only. At the default 256 MiB,
35 trials and 4 ranks, readback alone is 35 GiB across ranks. Each rank
also needs two device payload buffers and one CPU expected buffer,
plus temporary bounded chunks. This is correctness-first timing,
not sustained back-to-back throughput or a vLLM workload benchmark.

## Transport evidence (separate offline gate)

The worker requests INFO logs for INIT, GRAPH, P2P, SHM and NET and
sets a separate NCCL_DEBUG_FILE for every rank before importing torch.
The audit accepts only a complete version-3 numerical receipt and fresh
per-rank logs from a common communicator. Version-1 and version-2
receipts must be replaced by a fresh run; do not edit an old receipt to
pass. The v3 receipt includes the reviewed manifest digest, VMID,
complete expected PCI set, observed ordered HIP map, resident runtime
identity and rank-local BDF in each rank record. Duplicate JSON
keys, nonfinite constants, ambiguous numeric types and incomplete records
are refused. Run the audit in the original private log directory and
same guest boot. Supply the reviewed version-2 guest manifest and the
independent host-recorded SHA-256; the shared guest manifest validator
verifies its schema and digest without accessing PCI hardware. The exact
set of observed RCCL PCI IDs must match that manifest, and every rank
must match its recorded pre-collective HIP BDF. It checks
process/host/rank/evidence-device identity, PCI bus IDs, declared
collective channel count, and strongly connected
observed directed channel edges on each collective channel. It rejects
SHM, NET, indirect P2P, warnings, missing edges, ambiguous communicators
and unknown record formats. Supported explicit direct paths are
P2P/IPC (including read/CE variants) and P2P/direct pointer variants.
Other variants (including CUMEM) are intentionally not qualified by
this parser. The supported formats are based on RCCL 6.4.3/develop
source records; older/newer versions may require parser updates. The
packed bus identity conversion follows RCCL's busIdToInt64 in
[src/misc/utils.cc (ROCm 6.4.3)](https://github.com/ROCm/rccl/blob/rocm-6.4.3/src/misc/utils.cc).
The audit prints the verified manifest digest and current boot ID.
A missing or unrecognized log is NOT QUALIFIED, not proof of fallback.

A transport evidence PASS means observed channel setup records satisfy
this conservative policy. It does not prove that each collective
selected those channels, used a particular engine, or routed physically
through the switch instead of the root complex. Confirm actual host ACS
and BAR identity, compare matching hardware baselines, and use ROCm
profiling/PCIe counters where available. Do not infer physical routing
from normalized busbw alone or force NCCL options to bypass a failure.

## Acceptance

Require all of the following before advancing to application validation:

- torchrun exit 0 and RCCL NUMERICAL PASS with the expected counts.
- Complete version-3 numerical.json receipt: N ranks, warmup + iters verified
  trials, iters timed trials, no mismatches.
- rccl-transport.py exit 0 and RCCL TRANSPORT EVIDENCE PASS.
- Automatic manifest digest/PCI-set verification before collective
  creation, all-rank agreement, per-rank transport comparison, same boot
  and original directory, plus independent operator comparison of rank PCI IDs to
  lspci, the guest verification report and HIP results.
- Hardware-specific throughput and physical-route evidence reviewed.

Retain the console, per-rank logs, receipt, runtime versions and
environment information together with the raw HIP results. Keep private
logs out of Git; review them for host identifiers before sharing.
The audit is not a cryptographic attestation of log provenance. Same-boot
or same-directory evidence can still be stale if copied by a privileged
actor. Run the live audit before a reboot, preserve its output, and use
only the evidence from a successfully completed, controlled run.

## CI limits

Offline tests check parameter/rank validation, complete trial sequences,
timing and transport evidence parsing. A real CPU-only shared-object
fixture exercises the Linux resident-library discovery and HIP C ABI
binding without GPU hardware; mocked worker tests check refusal before
GPU selection or collective group creation. Separate CPU-only Gloo torchrun
tests exercise the same numerical loop across real processes, including
injected corruption at the last tensor element on a nonzero rank.
They are not RCCL GPU tests and cannot establish GPU or ROCm compatibility.
Physical qualification on the intended GPU/ROCm/PyTorch stack is required.
