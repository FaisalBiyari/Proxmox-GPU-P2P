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

## Remaining static audit work

Stage 1 remains open. Next review batches should address:

- Firmware complete-region allocation/containment, empty-window behavior
  and positive-path register programming using matching simulated devices.
- Recovery lifecycle interlocks, partial-write and interruption coverage;
  physical parent-bus side effects remain unqualified.
- Installer transaction interruption boundaries, path/ownership and
  schema integrity, including rollback under partial updates.
- Guest PCI/KFD and kernel diagnostic consistency, including evidence
  freshness and ambiguous device mappings.
- HIP cleanup and asynchronous error paths, collective metadata,
  numerical contract and transport parser adversarial cases.
- vLLM credential/readiness behavior and artifact/source trust boundaries.

Subsequent offline stages will add positive simulated firmware boots,
property/fault tests, upstream compatibility and performance research,
independent build reproducibility, licensing/history review, and
clean-room candidate validation. Physical GPU correctness, switch
routing, throughput, reset/recovery and boot qualification remain
outstanding. See COMPATIBILITY.md and RELEASE.md; keep the repository
private.
