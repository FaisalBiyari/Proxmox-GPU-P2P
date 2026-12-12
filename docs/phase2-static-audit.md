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

- Firmware sizing/allocation internals and positive-path register
  programming, with exact upstream implementation comparisons.
- Post-rescan resource/binding stability outside the selected subtree,
  broader lifecycle interlocks and failure-state completeness.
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
