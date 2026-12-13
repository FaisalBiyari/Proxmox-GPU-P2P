# 49 · Physical hardware qualification

This protocol qualifies an **exact reviewed revision on an exact host,
GPU set, guest and software stack**. It is not an unattended deployment
script. Read [90-safety.md](90-safety.md), [33-installation.md](33-installation.md)
and [40-validation.md](40-validation.md) first. Complete
[qualification-report-template.md](qualification-report-template.md)
as a private report, including failures and untested paths. See
[../COMPATIBILITY.md](../COMPATIBILITY.md) for the evidence levels.

## 0. Authorization and scope

Start with the reference platform (Mac Pro 2019, AMD V620, dedicated
PLX switch chains). The two four-GPU owner sets in
[../examples/reference-lab.conf](../examples/reference-lab.conf) are
historical reference inventory, not installation input. Discover actual
BDFs, complete bridge paths and owner assignments. Test each set alone
before testing both concurrently. Other GPUs, endpoints and unrelated
VMs are not test targets. Never extrapolate these results to other GPU
models, set sizes, kernels, machines, or mutually untrusted guests.

Select a full project commit SHA with a successful unified qualification
run at that SHA. Use the exact checkout for the host components, ROM
source, and guest tests. Record the CI URL and exact software versions.
Do not use CI synthetic ROMs or historical release binaries on hardware.

**Stage A below is inventory only. Stages B–G require an explicitly
approved maintenance window and independent recovery access.** Stop
all local VMs and GPU workloads before installation, recovery,
configuration changes or ACS restoration. Exclude HA/autostart,
migration, hotplug and competing administrative processes. Preserve
console access and a tested means to fully remove chassis power if
needed. Keep independent backups and identify a known-good restoration
path. Do not assume a warm reboot recovers wedged GPUs. If these
conditions cannot be met, report BLOCKED and stop after inventory.

No negative test should deliberately start an unguarded VM, cross an
ownership boundary, alter a live GPU register, force a missing BAR,
rebind a device, perform a raw reset, issue a global rescan or deliberately
trigger DMA corruption. Use the offline CI tests for destructive or
invalid-input scenarios. The administrative guard is not a security
boundary or guarantee against implicit resets by QEMU/VFIO.

## A. Read-only discovery and baseline

Collect privately, on the host, using the appropriate authorized account:

```sh
git rev-parse HEAD
git status --porcelain
pveversion -v
uname -a
cat /proc/cmdline
cat /proc/sys/kernel/random/boot_id
lspci -Dnnk
lspci -D -t
qm list
systemctl status gpu-p2p-acs-clear.service gpu-p2p-bars-rescan.service --no-pager
```

Record the actual machine, BIOS/EFI, CPUs, RAM, GPU PCI/subsystem IDs,
slot topology, negotiated PCIe link width/speed, physical addresses,
BAR flags/sizes, reset interfaces, IOMMU groups and VFIO binding.
For each reviewed GPU BDF, capture its sysfs resource, identity, driver,
IOMMU group and reset_method (if present); read, never write. A missing
or ambiguous reset interface must be investigated; do not change it
merely to make the guard pass. Use targeted ordinary PCI capability
inspection on approved bridges for ACS and link evidence; avoid raw
extended config dumps, BAR probes, and register writes. Capture current
and pending qm config views for all relevant VMs; keep these, full
kernel logs and system service logs private. Record failures and missing
utilities explicitly. Inspect both GPU sets and their complete physical
chains and unrelated descendants before authorizing any change.

Record known-good pre-change VM/application results if available, with
exact source revision and workload parameters. A historical number is
not a measured baseline for this campaign. A comparison with stock/
redirected or bare-metal operation is optional unless needed to substantiate
a performance or routing claim. Run such comparisons only using a
separately reviewed known-good configuration in a separate maintenance
window; do not toggle ACS under a running VM. Preserve the ability to
return to the approved baseline. If unavailable, mark the comparison
NOT TESTED and omit claims of improvement or bare-metal percentage.

## B. Installation, ownership and physical preparation

1. Capture backups and follow [33-installation.md](33-installation.md).
   Restore outstanding ACS state using the original installed tooling
   before replacing files, and resolve any recovery marker. Use the
   transactional installer with explicit maintenance confirmation.
   Record its status/transaction ID and hashes of installed files.
   Verify the original administrator configuration was preserved and
   that no boot service was implicitly enabled or hook attached.
2. Review the literal ownership configuration with
   [34-configuration.md](34-configuration.md). Confirm that all relevant
   VM configurations and live QEMU claims are consistent, each complete
   GPU set belongs to exactly one owner, chains are disjoint, and no
   unrelated endpoints would be affected. Verify actual VFIO binding and
   reset-interface prerequisites per [35-vm-guard.md](35-vm-guard.md).
   Refusal is a stop condition, not a reason to alter a reset setting.
3. Discover ACS candidates and, only if the hardware needs it, review the
   optional BAR recovery manifests. Review the security consequences
   and grant master/ACS authorization explicitly as documented. Keep
   services disabled during manual qualification. Never copy the
   historical bridge/physical addresses.
4. Follow [37-bar-recovery.md](37-bar-recovery.md) only if the BAR recovery
   path is in scope. Require a healthy-map dry-run and no-op apply/check
   if enabled and all expected BARs are already assigned; record that
   no PCI remove/rescan was issued. If BARs are genuinely unassigned,
   stop and review the exact previously known map and full manifest.
   Only then may the documented one-attempt recovery be authorized.
   Record before/after inventory, readiness marker, exact BDFs, binding,
   addresses, sizes and all unrelated topology. If no natural missing-BAR
   event occurs, mark actual remove/rescan NOT TESTED. Never force an
   unassigned BAR or remove a healthy device to exercise the path.
5. Review [36-acs-policy.md](36-acs-policy.md), capture original approved
   ACS values/journal, perform the documented dry-run, scoped application
   and readback with selected owners stopped. Confirm the policy only
   changes advertised managed bits on approved bridges. Record per-bridge
   original/desired/observed values and all nonapproved bridge controls
   needed to establish scope. Do not claim security isolation from
   IOMMU groups or a successful guard.

## C. Build and start one owner at a time

For each selected set (first A, then B with A stopped):

- Generate a new root-owned per-VM bundle per [32-generator.md](32-generator.md)
  using the *actual* assigned host BARs, effective guest physical width
  and conservative RAM/reserved-memory bound. Save every generated file
  and the host-recorded guest manifest digest. Do not reuse an old bundle
  that predates manifest v2 or the updated generated header.
- Build a fresh matching host-specific SeaBIOS image according to
  [20-build-rom.md](20-build-rom.md). Keep complete corresponding source,
  normalized .config, actual header, compiler/toolchain versions,
  source revisions and binary digest in private evidence. Verify the
  header and seal the exact deployed ROM with the independently recorded
  build SHA-256. Require the complete private bundle, no pending markers,
  and exact reviewed file inventory. The seal is not source proof.
- Configure the stopped VM using supported PVE interfaces. Back up
  existing firmware, memory, custom args and hook references. Use
  generated args exactly, explicit Q35/SeaBIOS, and the reviewed
  guard hook. Run the bundle check including the maintenance-only
  effective QEMU command check. Review current/pending VM configuration
  and actual chassis allocations; qm showcmd may activate storage.
- Retain any old debugcon log under a unique private name with the VM
  stopped. Start just this VM via supported qm start after approval.
  Retain exit status and guard output, including the matching configuration
  snapshot and successful bundle verification before and after ACS.
  Require fresh firmware
  `PCI: P2P PASS: fixed allocation and readback complete`, no refusal/
  disabled marker, and compare all mapped BAR0/doorbell addresses and
  sizes, every downstream window, upstream range and aperture to the
  reviewed profile. Account for inclusive register limits versus the
  profile's exclusive hi. A missing, stale or mismatching line fails
  the gate. Do not continue merely because Linux started.
- In the guest, record OS/kernel, boot ID, PCI topology, full boot
  diagnostics, ROCm/HIP/RCCL/PyTorch versions and GPU visibility settings.
  Transfer the version-2 manifest by a trusted channel; keep the
  independently recorded host digest separate. As documented in
  [41-guest-identity.md](41-guest-identity.md), run the guest verifier
  and retain a new JSON report. Require exit 0 and current-boot identity
  PASS. Verify amdgpu, all four KFD/DRM mappings, expected device/PCI
  identities, and clean readable kernel evidence. A partial log or
  unexpected diagnostic is not qualified. Record any false refusal for
  review rather than editing logs or weakening checks.

## D. Physical correctness and performance, one set at a time

Keep each GPU set idle apart from the current test. Never run peer/RCCL
qualification while vLLM or another workload uses the same GPUs. Use a
fresh private evidence directory for each set, boot and invocation.
Record exact argv, start/end times, exit statuses, log paths, binary
hashes and the boot/manifest IDs. An external timeout is a failed run;
a kernel-blocked process may not terminate on a timeout. Stop all further
GPU activity and use the recovery plan if a process remains blocked.

### Raw HIP transfers

Build peer3 from the candidate revision with the reviewed guest HIP
toolchain for the actual GPU architecture (gfx1030 only if confirmed).
Retain compiler output and binary SHA-256. Follow
[42-raw-p2p.md](42-raw-p2p.md). For each four-GPU set, require:

| Run | Parameters | Expected PASS counters |
| --- | --- | --- |
| Small smoke | 4 GPUs, 1 MiB, iters 1, warmup 0 | 12 pairs, 36 verified, 36 timed, wrong=0 |
| Full | 4 GPUs, 512 MiB, iters 3, warmup 1 | 12 pairs, 144 verified, 108 timed, wrong=0 |

Use the manifest-bound peer3-run.py invocation for each guest run;
require exit 0, PEER3 EVIDENCE PASS, the v2 receipt and its matching raw
log SHA-256. The runner passes the exact reviewed BDF set and checks every
pair, mode, trial, final PASS, timing/rates and summary. Preserve the
independently recorded binary digest and host manifest digest. Repeat
full guest PCI/KFD/kernel verification after the run, compare identities
and boot to the pre-run report, and independently compare printed HIP
PCI BDFs to the reviewed manifest, not GPU ordinals. Save per-pair min/median/max
bandwidth for copy, SM-store and SM-load, not only the fastest result.
Repeat the full run with a second reviewed seed to expose stale-data
errors. For 4 GPUs, the default full run performs about 288 GiB of
owner-local readbacks; budget the maintenance window accordingly.

### RCCL collective correctness and channel evidence

Use the intended reviewed ROCm PyTorch environment and exact four-rank
single-node torchrun invocation from [44-rccl-validation.md](44-rccl-validation.md).
For each set require the following in distinct fresh log directories:

| Run | Parameters | Expected numerical receipt |
| --- | --- | --- |
| Small smoke | 1 MiB, iters 2, warmup 1 | 4 ranks, 3 verified trials, 2 timed, 262144 words/rank/trial, wrong=0 |
| Full | 256 MiB, iters 30, warmup 5 | 4 ranks, 35 verified trials, 30 timed, 67108864 words/rank/trial, wrong=0 |

Require manifest validation and full HIP ordinal/PCI agreement before
collective group creation, torchrun exit 0, valid version-3 numerical.json,
and successful separate manifest-bound rccl-transport.py audit for each
run. Audit in the
same guest boot and original private directory using the reviewed host
manifest digest as described in [44-rccl-validation.md](44-rccl-validation.md). Preserve all rank logs, console,
receipts and transport EVIDENCE output. Decode packed hexadecimal RCCL
PCI identifiers using the actual installed version's format and compare
with the same four guest BDFs and each rank's pre-collective HIP BDF; do
not assume firmware order. Preserve the observed loaded runtime identity
and verify the actual ROCm packaging. Record
normalized algobw/busbw in GiB/s and their min/median/max. Unknown log
formats, ambiguous channel records or SHM/NET fallback are not a PASS.

### Physical route evidence

BAR identity, expected bridge windows, ACS readback, correct peer
transfers and RCCL direct-channel records are necessary evidence.
They are not direct measurement of physical routing. If claiming
switch-local traffic, collect independent topology-appropriate PCIe
switch/root-port traffic counters or an equivalent validated measurement
of peer TLPs during the timed operation, with matched idle and redirected
baselines and a clear account of background traffic. Owner-local CPU
readbacks and initialization in the correctness harness contribute
uplink traffic; do not use whole-harness counters as peer-only counters.
Record counter source, direction, units, sampling window, scope,
limitations and raw observations. If suitable counters/route evidence
are unavailable, mark physical route UNCONFIRMED and describe the
indirect evidence accurately. No universal GiB/s threshold, proof of
an SDMA engine, or security isolation claim follows from these tests.
Use a pre-reviewed hardware-specific performance target if a throughput
claim is required; compare identical test parameters and units.

### Application test (TP4)

Stop validation processes and verify all GPU resources are idle. Use
[46-vllm-serving.md](46-vllm-serving.md) with the reviewed local model,
ROCm/vLLM venv, explicit tuning and private API credential. Preserve the
existing benchmark parameters if comparing against historical results;
use a supported context size and do not force 240K on a 131072-token
configuration. Record model revision/hash, dtype, actual context,
sequence/batch parameters, prompt/output token counts, workload seed,
TP, vLLM/RCCL versions and any environment overrides. Never include API
keys, model contents or sensitive prompts in a report.

Require successful startup, the identity-bound authentication probe
using the current launch console's independently recorded SERVING_IDENTITY,
and known inference requests with nonempty/valid expected outputs. Record
local process/socket ownership verification and structural path checks;
retain the private launch/probe evidence without the API credential. Compare generated tokens
or task results using an agreed reference and deterministic settings
where available; do not promise bit-identical stochastic output.
Retain independent serving communicator log review, not a single
grep match. Record measured TTFT, decode throughput, aggregate
throughput, peak GPU memory, context, request concurrency and repeated
trial dispersion. For a historical performance comparison, use the same
model revision, prompts and parameters; otherwise label separately.
Remote gateway testing is separate; do not expose the backend to LAN
or Internet just to qualify local serving. Stop serving and confirm
workers exited before proceeding.

## E. Concurrent disjoint sets

Only after both sets have passed their individual gates, start both
approved owners using unchanged configurations. First validate both
guest manifests and fresh firmware logs. Confirm host ownership and
ACS policy of the two disjoint physical chains; do not reapply ACS on
a running owner's chain. Run smoke raw then smoke RCCL on the separate
sets concurrently, followed by full raw and full RCCL in separate
phases (one workload per set). Test simultaneous authenticated TP4
serving only if both individual application tests passed. Record
per-VM results, host health and comparable performance versus solo
runs. Do not claim concurrent qualification based on solo results.
Stop both workloads and verify both VMs can shut down and restart
normally. Check host and guest diagnostics, PCI resources and policy
after lifecycle changes. Any blocked shutdown requires offline
recovery, not forced PCI removal.

## F. Lifecycle, optional services and rollback

Proposed qualification coverage: two additional clean guest stop/start
cycles per owner, a controlled warm host reboot and a controlled cold
host boot (each separately authorized; out-of-band console and power
recovery required). This is a proposed minimum test matrix, not a
promise of reliability. Preserve evidence under unique boot IDs.
Do not schedule a reboot or cold boot without separate explicit
operator authorization and a complete backup/recovery plan.

Before service enablement, record ordinary manual apply/restore
results. If optional boot services are in scope, enable only the
individually qualified services as described in
[33-installation.md](33-installation.md); keep VM autostarts/HA
excluded during initial controlled boot testing. Verify actual service
ordering, exit status, readiness marker if enabled, current ACS readback
and absence of unintended PCI changes. After each approved host boot,
revalidate the host maps and bundles before starting each VM; repeat
the identity, raw smoke, RCCL smoke and transport checks. Repeat full
tests if relevant hardware/runtime/profile changed; do not reuse stale
evidence. For cold boot, qualify any naturally observed missing-BAR
condition only via the explicitly reviewed recovery path. Report
NOT TESTED if no such condition is observed.

During a final separately approved maintenance window, stop all
workloads and VMs. Demonstrate explicit ACS restoration/readback with
original ownership/allowlists retained and compare original managed
bits, preserving other bits. Follow [33-installation.md](33-installation.md)
for rollback, including restoring ordinary VM configuration and hook
references before rolling back host files, retaining source, ROMs,
configuration and journal evidence. Verify the resulting installed file
hashes/modes and original ordinary VM behavior where safe. If returning
to the candidate configuration, repeat full qualification after
reinstall/regeneration as needed. Do not clear markers, rewrite hashes,
or blindly re-enable legacy units. An interruption, unexpected drift or
hardware error is a BLOCKED/FAIL result until reviewed offline. Do not
simulate interruption by killing a live PCI or installation operation.

## G. Final report and promotion

Complete the private report template with each stage's status, precise
versions/commit, both mappings, boot IDs, numerical counters,
performance, route evidence, lifecycle results and rollback outcome.
Use PASS, FAIL, BLOCKED, NOT TESTED or N/A, with a reason for every
non-PASS. Never describe skipped hardware tests as passing. Mark
individual operating modes separately (solo, concurrent, recovery,
boot persistence, serving). Only promote an exact scope if its required
identity, correctness, transport, lifecycle and recovery/restoration
gates have reviewed PASS evidence and no unresolved failures. A claim
of measured switch-local route requires route evidence; otherwise
report indirect results and unconfirmed routing explicitly. Optional
untested paths must remain unqualified and disabled.

Record whether the host was returned to its previous state or left
in an explicitly approved, requalified candidate state. Hash all
private report artifacts, retain raw evidence securely, and provide
a sanitized summary for public documentation only after review.
This is not an instruction to change repository visibility. Historical
release cleanup, licensing review and release integrity requirements
in [../RELEASE.md](../RELEASE.md) remain independent publication gates.
