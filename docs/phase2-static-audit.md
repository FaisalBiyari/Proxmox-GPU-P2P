# Extended offline qualification — Stage 1

## Scope and baseline

Start from 52df7b27d0ee5e92cd20fef13d09bcfc921c1fc3 (all eight
qualification jobs passed in run 47795136127; 255 Python tests).
No physical GPU, live Proxmox node, VM settings, firmware deployment,
or release asset was changed during this audit.

## Batch 1: integrated host-side safety review

| Finding | Corrected behavior |
| --- | --- |
| QEMU recognizes --foo aliases (v10.2.0 system/vl.c lookup_opt), but ownership scanning recognized only single-dash options | Normalize both forms before processing device/readconfig/set options |
| QEMU JSON duplicate keys and alternative effective device syntaxes | Reject duplicates and count all managed device forms; compare exact expected topology, ROM and global values |
| Blocking special files, hard links and unsafe mode bits in privileged opens | O_NONBLOCK before fstat; root-owned single-link regular files; private guard lock |
| ACS configuration and companion loaded before acquiring the lock shared with recovery/installer | Acquire ACS lock before loading current companion/configuration; check also rejects outstanding recovery and stale boot/config readiness |
| Guard and rescan BAR validation weaker than generated profile contract | Require full 64-bit prefetchable memory type on assigned BAR0; reject malformed typed unassigned BARs; retain explicitly reviewed all-zero missing BAR recovery case |
| ACS accepted any same-slot endpoint that was VFIO bound | Only configured AMD GPU/display/accelerator and same-vendor audio auxiliary functions in affected slots/groups; reject unrelated classes, boot VGA, SR-IOV functions and active VFs |
| Generator accepted unsupported PCI identities and topology | AMD-only, valid subsystem identity, 2–8 GPUs at distinct physical PCI slots, no SR-IOV partitions or active VFs |

Regression tests are synthetic and use no host PCI configuration writes.
The first 17 added Python cases passed with all 255 baseline tests
(run 49029394688, revision bb5d2a9); additional effective-command
and stale-readiness checks extend this batch. CI floors retain all
18 new test cases (273 Python tests total, 260 ordinary and 13 root
fixtures). Require the successful qualification run at the actual
candidate SHA; an earlier run is not sufficient.

The complete Batch 1 qualification subsequently passed at da302e2
(run 49029686077; 273 Python tests and all eight jobs).

## Batch 2: firmware arithmetic and recovery state

The recovery inventory now includes subsystem IDs/revision where supplied by
sysfs. Before a mutating recovery, collect all PCI resource rows, driver
bindings/overrides and IOMMU group paths/memberships. Recheck the complete
snapshot before each removal and all unaffected devices immediately after
each successful re-enumeration. Advance the expected snapshot only for
the verified subtree. Subsequent removals must preserve previously
recovered subtrees. Compare the final snapshot again before marking ready.
A drift or read failure blocks qualification; retain the pending marker
and original/per-attempt evidence if mutation has begun. Do not assume that
a parent-bus rescan is harmless to siblings or upstream bridge windows.
Even a legitimate resource adjustment outside the reviewed subtree now
requires offline review. A healthy no-op recovery still does not issue
remove/rescan.

The enabled SeaBIOS firmware uses checked u64 sums, subtraction and
alignment during PCI sizing and root/high allocation, rejects non-power-
of-two BAR sizes and chooses an aligned root I/O base within the allowed
range. The disabled profile continues to use upstream arithmetic and
placement. The CPU arithmetic regression compiles the actual C helpers
extracted from the firmware patch with UBSan and tests exact boundaries,
overflow, underflow and invalid alignment. It does not exercise full PCI
allocator traversal or programming. Five C-helper cases and eight
recovery cases extend the suite to 286 Python test cases (273 ordinary,
13 root fixtures); the CI coverage floors retain them.

The full enabled-profile positive mapping path remains untested. In
particular, review empty/zero-size bridge windows, mixed ordinary and
fixed-region placement, and end-to-end containment/readback under a
matching emulated PCIe topology before expanding the supported scope.
Do not interpret successful compilation, arithmetic tests or the existing
missing-topology refusal boot as proof of that positive path.

Batch 2's complete qualification passed at 8648cb7
(run 49031382158; 286 Python tests and all eight jobs).

## Batch 3: complete-region firmware preflight and file transactions

SeaBIOS creates zero-sized entries for empty bridge windows. These no
longer fail high-memory planning just because they have no resource size,
nor pass through the normal addr + size - 1 limit calculation. The enabled
firmware writes explicitly disabled I/O, memory and prefetch windows and
requires readback showing they are disabled. Enabled bridge I/O reserve
sizes are rounded to their required alignment. Before resource-register
programming, the enabled allocator checks ordinary and fixed regions,
alignment, bridge granularity, address width, parent-window containment,
fixed overlap, and unique child-window propagation in ascending bus order.
This is in addition to the checked arithmetic and fixed-register readback.
The disabled firmware continues to use its upstream allocation path.

Eight new CPU cases compile the real region and empty-window functions
from the patch under UBSan with simulated region lists and PCI registers.
They cover a valid layout with ordinary and fixed regions and an empty
window, containment failure, alignment/granularity failure, overlaps,
mixed placement in one region, invalid child bus/duplicate windows,
32-bit resources placed high, and empty-window programming/readback
failure. These are targeted functions, not an emulated PCI endpoint or
a positive full SeaBIOS boot with the planned GPU topology.

The installer now rejects duplicate metadata keys, inconsistent
predecessor snapshots and invalid installed modes/config snapshots.
Recheck the destination immediately before each write and the exact
snapshot content/mode before using it. Revalidate the complete intended
file inventory and transaction metadata after daemon-reload and again
after updating the head. The pending marker is removed only after those
checks. Rollback still preserves the administrator-managed configuration.
Ten additional isolated root fixtures cover late destination or snapshot
drift, metadata ambiguity, predecessor corruption/mismatch, altered modes,
unexpected head changes and interruption after the head update but before
clearing the marker (both install and rollback). These checks assume
cooperating maintenance locks and trusted root; they are not a defense
against concurrent privileged writers or a proof of filesystem-wide
atomicity or physical hardware recovery.

CI now requires 304 Python test cases (281 ordinary, 23 root fixtures).
All eight firmware helper tests passed in run 49033540749; the first
eight new installer cases passed in run 49033454471. Superseded workflows
may be cancelled. Require the final full CI at the actual candidate SHA
before using the new code, and qualify the full positive firmware path
during the next simulated-hardware stage. The full qualification at
241ea579787a7ff730e538fea3704319c0b20c5a passed all eight jobs in run
49033724266: 281 ordinary and 23 root fixture tests, zero skips. Both
ROM variants matched their same-run rebuilds; public artifact uploads
were skipped. Physical qualification and historical distribution
blockers are unchanged.

## Batch 4: guest identity and collective evidence (part A)

Stage 0's source-level remediation passed all eight qualification jobs
at ea9582825132002c002b0a95708d3a56965c9706 in run 49035870225,
with 313 Python tests, zero skips and no public test ROM uploads.
Administrator archive/withdrawal, history review and governance remain
separate outstanding work; see [Stage 0](50-public-exposure.md).

The guest verifier refuses noncanonical/out-of-range KFD node identifiers
and a zero boot ID, checks BIOS mode again, and repeats kernel diagnostics
after PCI/KFD readback. No new hardware writes or performance changes.
The snapshots remain non-atomic and require controlled device lifecycle.

Collective v2 evidence enforces exact rank/configuration and runtime
metadata, strict numeric/Boolean types, consistent boot and directory,
complete visibility/tuning keys, and no duplicate/nonfinite JSON control
records. UUIDs must all be available and case-insensitively distinct or
all unavailable (some ROCm PyTorch versions lack this attribute). The
transport audit now requires the exact reviewed guest manifest plus its
independent host digest; it checks the observed packed PCI set against
the manifest, the original log directory, current boot and evidence-device
prefix. The packing follows RCCL 6.4.3/develop busIdToInt64. An older
version-1 receipt is not accepted; repeat the run, never edit a receipt.
These checks are not an independent HIP PCI query, a cryptographic
attestation, physical routing proof, or proof against privileged replay.

Five guest and ten collective tests add 15 cases; the CI floors now
require 328 Python tests (305 ordinary, 23 root). Check the actual final
candidate run; a coverage floor alone is not a passing test result.

### Batch 4: HIP cleanup safety (part B)

Either HIP stream can reference both allocations. The shared cleanup
contract attempts both drains and refuses all destructive cleanup if
one fails or a preceding operational HIP call left completion uncertain.
After successful drains, release proceeds in order and stops on the first
failure; the destructor never retries the ambiguous sequence. Partial
construction records only successful handles/allocations and preserves
the original exception. No change to kernels, payload, numerical oracle,
transfer modes, or timing boundaries. CPU tests exercise the actual
shared gate under UBSan (normal order, eight failure positions, previous
runtime uncertainty). The actual HIP translation unit must still compile
in CI; runtime recovery is not established by these CPU fixtures.

### Batch 4: vLLM serving security (part C)

The local readiness checker requires the independently recorded
SERVING_IDENTITY (boot ID, PID, start ticks) emitted before foreground
exec. It checks the dedicated UID, network namespace and exact accepted
TCP socket inode in the expected process before every HTTP request;
no automatic reconnect is permitted after verification. It refuses
ambiguous process identity, duplicate/nonfinite JSON and unrelated
socket ownership. Real local HTTP fixtures exercise positive and
negative paths without vLLM or GPUs. This is not cryptographic peer
identity or proof against root/the serving UID, and the actual vLLM
HTTP process architecture remains to be qualified.

The wrapper checks canonical trusted venv and executable paths before
activation. The bounded model tree scan refuses symlinks, foreign
ownership/write access, special files and empty weights. Loader injection
overrides are refused, inherited PYTHON* overrides are stripped for the
child, and structural paths/key are rechecked after preflight. This does
not replace independent package/model hash review or protect against
trusted code already executed. Materialize reviewed cache-linked model
files if needed. Preserve the existing TP4, RCCL, dtype, context length,
GPU-memory and HTTP port settings, as well as reviewed ROCm tuning.

Fourteen new Python cases raise the mandatory total to 342 (319 ordinary,
23 root). Check the final candidate CI results; this count alone is not
execution evidence. The Part C consolidated run 49071793336 at
649e66f358fdadf7f6ecf6d3a76bb6690eed1cb1 passed Python, installer,
RCCL contract, native HIP compilation, peer3 CPU and firmware jobs;
the Gloo job was cancelled when superseded, so no full pass is claimed.

### Batch 4: host recovery and lifecycle interlocks (part D)

The recovery idle check now re-reads local VM status and inventory,
checks the executable symlink as well as argv[0], recognizes additional
VFIO/IOMMU descriptor forms, and rejects missing inspection evidence for
a still-present process. Recovery apply (including no-op qualification)
requires active pmxcfs and an idle host. After the durable attempt marker,
recheck the complete PCI plan, resource baseline, idle state, boot and
configuration before removal. Verify the final idle/resource state again.
Preserve both errors if removal and the single scoped rescan fail. Final
readiness publication failure invalidates ready and attempts to restore
pending evidence. Disabled apply and file transactions invalidate old
readiness. The guard reads only bounded private readiness records with
unique JSON keys. The recovery and ACS installed companion loaders compile
the exact bytes from validated nonblocking descriptors rather than reopen
paths or use cached bytecode.

The installer rechecks maintenance, marker and head at each operation
boundary, around daemon-reload and before completion. Reject incomplete or
duplicate systemd properties; check for source metadata changes during
reads. Rollback/recovery recheck attached hooks/raw args. Invalidate old
BAR readiness only after creating pending; a final marker unlink/fsync
failure attempts to restore pending. ACS journal parsing rejects ambiguous
keys/versions/metadata; selected owners must remain stopped before each
operation and rollback. Late activity or uncertain rollback stops further
register writes and retains journal evidence. No changes to the ACS bit
mask, approved topology, scoped rescan policy or performance settings.

Eighteen new recovery cases, six installer cases (four root fixtures),
five ACS cases and two entrypoint cases increase the mandatory Python
coverage floor to 373 (346 ordinary, 27 root). The early run 49073000886
passed installer fixtures but exposed three outdated companion-loading
mocks in the ordinary suite; these were reconciled without dropping
coverage. The final run 49073222617 at
0c69088f72a99b7e653a22146223758b6371d74e passed all eight jobs,
373 Python tests without skips, and the required aggregate gate.
Snapshots
and locks are not atomic PVE startup exclusion. Permanent storage errors,
process death at a commit boundary, other writers, kernel consumers and
physical PCI behavior remain outside these offline guarantees. Further
lifecycle, firmware simulation, evidence and source review remain open.

## Batch 5: raw HIP device identity and numerical evidence (part A)

The raw executable requires an independently reviewed complete PCI set
(--expected-bdfs) in addition to the count. Normalize full PCI identities
without truncating nonzero high domain digits; reject duplicates,
malformed IDs or foreign devices before peer queries or allocations.
Recheck the ordinal-to-PCI mapping before/after each pair. Constructor
HIP setup errors now also set sticky uncertainty for conservative cleanup.
The kernels, timing interval, payload, oracle, and performance parameters
are unchanged; the v2 log emits round-trip precision for timings/rates.

The new unprivileged peer3-run.py validates the independently recorded
host manifest digest and the reviewed local ELF binary SHA-256; executes
the verified descriptor, checks boot and manifest after exit, and audits
the complete ordered numerical log. It independently checks each trial
seed, payload/guard size, result, duration/rate, per-mode summary, all
counts and exact final PASS. No success receipt on detected failures;
record private log and v2 receipt with binary/manifest/log digests and
runtime/visibility metadata. The complete root guest identity and kernel
checks before/after remain separate requirements. This is not physical
routing proof, cryptographic attestation or protection from the workload
UID/root or a malicious binary. Device snapshots are not atomic.

Sixteen new Python tests raise the required floor to 389 (362 ordinary,
27 root). The native CPU contract checks exact-set and ordinal drift
refusals, and the Python auditor consumes the actual shared C++ fixture
log in CI. The HIP build gate checks the new required CLI options.
Final run 49076129995 at a2475bb0f04c6022995eefcb9cbe7525c308561f
passed all eight jobs and 389 Python regressions without skips.
Direct count-only invocations and previous log formats cannot qualify
this revision. Follow the updated raw validation ladder and private report.

## Batch 5: deployment bundle and cross-component integrity (part B)

The privileged generator validates root-controlled companion ancestry and
opens bounded nonblocking regular descriptors, compiles the checked bytes
directly, and never falls back from a missing installed guard to an
unrelated source checkout. Generation, sealing and explicit effective
command inspection share the host-then-ACS lock order. Verification
shares the ACS lock without reacquiring a hook-held host lock; reload the
current companions under that lock.

Bundle creation is exclusive and private (0700 directory, 0600 files),
uses a durable .bundle-pending marker, syncs each file and directory,
and validates all file bytes, inventory, boot/configuration, PCI map
and stopped VM before publication. Sealing requires the independently
recorded reviewed build SHA-256 and an exact-size stable ROM read. The
separate .seal-pending marker gates publication; recheck ROM and bundle
before removing it. Detected interruption or final directory sync failure
retains or attempts to restore pending. Verification refuses incomplete
and extra members, unsafe modes, unbounded reads, unstable metadata and
PCI drift; build evidence must be stored separately. Preserve failures
and regenerate rather than deleting markers. Existing complete seals
retain their format and require independent build reconciliation.

The guard, generator, ACS and BAR recovery share bounded configuration
descriptor reads. Pre-start passes a canonical parsed-config digest to
both helpers. ACS checks configuration, boot, recovery readiness and
owner state at mutation/rollback boundaries. The guard rechecks its
snapshot and verifies the deployment again after ACS before PASS;
a late refusal retains any journal, not an automatic extra mutation.

Nineteen generator tests, six guard tests, two ACS cases and two safe
configuration entrypoint cases raise the Python floor to 418 (391 ordinary,
27 root). The final run 49078103881 at
3090518b6b259c1edf927f4091eed442f503e6c7 passed all eight jobs and
418 Python tests without skips. No physical PCI
writes or VM startups have been performed. These are cooperative locks
and non-atomic snapshots, not lifetime exclusion or protection against
privileged external writers. Further source-loader and filesystem fault
review and RCCL pre-collective manifest binding remain open.

## Batch 5: installer source trust, RCCL pre-collective identity and privileged commands (part C)

The installer now captures all root-controlled source files under both
maintenance locks, validates bounded regular single-link descriptors,
checks exact shell bytes through stdin with a minimal environment, and
compiles privileged companions from the same captured snapshot used
for staging. Recheck the snapshot before beginning and at file/transaction
boundaries. Validate the actual staged administrator/new configuration
instead of a separately read live copy. No cached bytecode or second path
load is used. Fixed executable and environment checks cover installer,
guard, ACS status and guest dmesg; diagnostics refuse rather than being
silently accepted. Captured output length checks do not impose a
kernel-level bound on subprocess output or duration.

RCCL now validates the independently recorded host manifest digest
before selecting GPUs or creating a collective group. Require one
unambiguous already-resident AMD HIP runtime mapping, verify file
device/inode, use RTLD_NOLOAD and explicit HIP C ABI signatures, and
check the complete PCI set and selected rank. All ranks must agree on
the same reviewed manifest, runtime and ordered PCI map over Gloo before
RCCL creation; recheck before and after the run/teardown. The separate
v3 transport audit matches each rank's log PCI identity to the pre-run
HIP mapping and manifest digest (not just a matching aggregate set).
Older receipts must be rerun. New receipt/log writes/readbacks use
private permissions, stable descriptors and directory synchronization
for publication. A CPU shared-object fixture tests the actual Linux
loader/API boundary, with mocked worker refusal before collective
creation. This is not real ROCm qualification; differently packaged
or multiple resident runtime images are intentionally refused.

The guest manifest reader checks full descriptor metadata stability.
The guest compiler is loaded from validated source bytes, not cached
bytecode, with root-owned ancestry for root verification and reviewed
user/root ancestry for unprivileged parsing. Guest reports use exclusive
private output and file/directory synchronization; recheck the manifest
and boot before publication. The initial script itself must already be
trusted. No new hardware or performance qualification is implied.

Seven installer tests (five root), twelve RCCL cases, four guest cases,
one guard and one ACS test raise the mandatory floor to 443 Python
regressions (411 ordinary, 32 root). Intermediate installer and RCCL
candidates passed 425 and 437 tests, respectively, without skips.
The final run 49120840062 at b58ee29b1c4ca775ffb8b0fe792cbde7b9ffb022
passed all eight jobs and 443 Python tests without skips.

## Batch 5: final source and readiness evidence audit (part D)

Firmware evidence now hashes and parses a single bounded snapshot,
requires exact 256 KiB ROMs and typed digest records, validates strict
gzip/tar boundaries and source inventory, and validates the complete
candidate before writing provenance/checksums. Recheck actual package
bytes before and after publication. The independent verifier requires a
reviewed checkout at the pinned upstream revision and exact project
commit; checks every upstream export against its committed Git blob;
applies the exact reviewed patch to a fresh temporary tree; compares
both source archives with independent reconstruction, including the
regenerated synthetic header; and recomputes the full notice-line
inventory. No archive code is executed. Same-toolchain paired builds
and source comparisons are not independent build attestation or legal
clearance. Normalized .config and build outputs still need independent
rebuild verification.

Recovery checks exact bounded private pending bytes before and after
operations, refuses changed or missing evidence, preserves altered
records, and attempts to restore missing interlocks. Repeat idle,
boot/configuration and complete PCI inventory/resource validation
before and after readiness write and pending removal, including no-op
qualification. No new removal/rescan retry or hardware policy changes.
Detected drift invalidates ready. Marker durability and atomic startup
exclusion cannot be guaranteed against permanent storage failure,
abrupt process death or noncooperating privileged writers.

Eleven ROM evidence tests and five recovery tests increase the
mandatory floor to 459 (427 ordinary, 32 root). Earlier intermediate
candidates passed 452 and 457 Python tests. Require successful final
qualification at the exact candidate SHA before declaring this static
audit baseline complete; no physical qualification is implied.

## Migration and constraints

The strengthened checks are intentionally fail-closed. Inspect actual
Linux resource flags, AMD PCI/subsystem IDs and PCI function classes
rather than editing them to pass. Existing reference V620 deployment
intent is unchanged, but physical behavior has not been requalified.
Use the complete transactional installer during an approved maintenance
window; do not replace individual installed companion files on a live
host. Preserve the existing config and prior reviewed bundle/ROM.

The ACS snapshot lock excludes cooperating installer and recovery
operations during the helper call. It does not make a PVE hook and
subsequent QEMU launch atomic, stop privileged external configuration
changes, or enforce isolation against an unguarded VM or a device.
Keep the documented external start/configuration exclusion in effect.
The unassigned all-zero BAR case requires a previously reviewed exact
expected map and full recovery manifest; no inferred size is accepted.

## Static audit disposition and next gates

The planned Stage 1 static correction batches are implemented. Closure
is conditional on the exact final CI gate, not merely a test count.
This is a bounded review of the existing implementation; it is not an
exhaustive proof that all bugs or unsafe races have been eliminated.
Known residual risks are carried into explicit later qualification gates:

| Residual requirement | Next gate |
| --- | --- |
| Firmware successful matching-topology boot and independent PCI config readback | Stage 2, [simulation plan](phase3-simulated-firmware.md) |
| Expanded malformed input, property and interrupted filesystem/PCI state coverage | Stage 3 |
| Actual QEMU/PVE/ROCm compatibility; native async errors and performance | Stage 4 and physical Stage 8 |
| Independently reproducible normalized config, binary and full build environment; SBOM/attestation | Stage 5 |
| Full history, binary assets, third-party terms and public exposure review | Stage 0 administration and Stage 6 |
| Trusted clean-room deployment and exact candidate integration | Stage 7 |
| Physical startup, resource recovery, ACS, DMA isolation limitations, peer/collective correctness, routes and throughput | Stage 8 |

The initial privileged scripts and workload environment must already be
trusted; source and digest checks do not authenticate malicious initial
code or protect against same-UID/root writers. Cooperative locks do not
cover PVE's full startup/lifetime or external hardware changes. Runtime
markers are boot-local except for installer pending. The kernel may
block operations despite subprocess timeouts. Historical results remain
unqualified for this revision. All of these constraints remain in force.

No new binary distribution or hardware configuration is approved.
The maintainer has elected to keep the repository public. See
[COMPATIBILITY.md](../COMPATIBILITY.md), [RELEASE.md](../RELEASE.md)
and [public exposure remediation](50-public-exposure.md).
