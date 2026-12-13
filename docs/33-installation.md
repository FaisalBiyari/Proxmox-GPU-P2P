# 33 · Host installation, service activation and rollback

Read [90-safety.md](90-safety.md) first. Installation changes host files;
it is not authorization to relax ACS, remove PCI devices or start VMs.
The supported installer layout is the default local snippets path
(/var/lib/vz/snippets), /usr/local/sbin and /etc/systemd/system on a trusted
standalone PVE maintenance host. Custom snippets storage, symlinked
destinations, package-managed units and unit drop-ins require a separately
reviewed manual migration; the installer refuses unsafe paths/overrides.

## 1. Prepare a maintenance window

Use an independently reviewed checkout of the intended revision. Run
the installer as root from a reviewed root-controlled checkout, for
example under /root. Every source directory and ancestor must be a real
root-owned directory, not group/world writable; every installed source
member must be a root:root regular file, single-linked, non-writable by
group/others and bounded in size. Do not invoke a root interpreter from
an unreviewed or user-writable checkout. Keep a copy of the reviewed
source and record its commit/digests independently before invocation.
The initial installer process is already trusted code; its checks cannot
authenticate a malicious installer or protect against another root user.

Record all existing VM configurations (current and pending), hookscript
references, onboot/startup settings, HA resources, service enablement,
GPU bindings, PCI topology, ACS control state, ROMs, bundles and the live
/etc/gpu-p2p.conf in secure backups outside the checkout. Keep an offline
copy and console access. The installer snapshots only the files it owns;
it is not a complete PVE backup or a hardware rollback tool.

Stop ALL local VMs and GPU workloads. Prevent concurrent starts, migration,
HA restarts, schedules, driver changes and PCI operations throughout the
maintenance window. These are operator responsibilities, not actions the
installer performs. Do not stop pve-cluster; /etc/pve must remain mounted.

If the project units already exist, disable and stop them (inspect status
afterward; do not ignore errors). If ACS has been changed, restore it with
the ORIGINAL installed tools/config while all affected VMs are stopped,
following [36-acs-policy.md](36-acs-policy.md). Retain the journal and
configuration until restoration succeeds. An unresolved rescan marker or
nonempty ACS journal prevents installation/rollback. Reboot does not by
itself establish restoration of isolation. Review legacy deployments
without journals manually before adoption.

## 2. Install the complete companion set

From the trusted repository root:

```sh
sudo /usr/bin/python3 -I scripts/install-host.py status
sudo /usr/bin/python3 -I scripts/install-host.py install --maintenance
```

The installer verifies PVE configuration filesystem availability, disabled
and inactive (or failed) project units without pending jobs or overrides,
stopped VMs, no local QEMU/VFIO consumers detected by the existing recovery
preflight, and no unresolved PCI/ACS recovery state. It takes the guard
then ACS lock before privileged companion execution. It captures all
installable sources once, checks Python syntax and the exact captured
shell bytes via stdin with a clean environment, and compiles companions
from those same validated bytes (no cached bytecode or second path load).
The inert template and actual staged configuration are validated; the
source snapshot is checked again before pending and around transaction
boundaries. Fixed systemctl/findmnt/qm executables, closed stdin, clean
environment and diagnostic-output checks reduce subprocess ambiguity.
Unexpected diagnostics are a refusal; investigate rather than suppress.
It installs the eight host command files, hook
wrapper, two units, and the inert configuration only if missing. Existing
configuration is preserved byte-for-byte with its permissions. It does not
install a ROM or generate a bundle.

If a reviewed legacy installation contains differing files, first preserve
independent backups and verify the destination paths, then explicitly use:

```sh
sudo /usr/bin/python3 -I scripts/install-host.py install --maintenance --adopt-existing
```

This switch is for the first tracked installation only. Upgrades refuse
unexpected drift of tracked components, except the administrator-managed
configuration. The transaction records old/new SHA-256 digests and modes,
snapshots old and new file contents, writes a persistent pending marker,
atomically replaces individual files, reloads systemd, and clears the
marker only after rechecking the complete installed file inventory, exact
snapshot hashes/modes, metadata and transaction head. Each write is
preceded by a fresh destination and source snapshot check. Recheck the
maintenance conditions, exact pending marker and expected head before
each file operation, around daemon-reload and before clearing pending.
Incomplete/duplicate systemd properties, changed file metadata and
source drift are refused. If the reviewed checkout changes during an
interrupted transaction, restore the same reviewed revision for recovery;
do not modify snapshots or bypass pending. Captured-output checks do not
bound a kernel-blocked subprocess or provide an atomic filesystem snapshot. Rollback and recover also recheck that project hooks/raw args
remain detached. Install, rollback and recover invalidate any previous
BAR readiness receipt after establishing the pending interlock; fresh
recovery qualification is required before using enabled BAR recovery.
If final pending unlink succeeds but directory sync fails, attempt to
restore the original marker and fail. Permanent filesystem errors may
make the interlock unreliable; keep the host offline. Duplicate metadata
keys and inconsistent predecessor snapshots are refused. Multiple files
are NOT an atomic filesystem transaction. Do not resume VM operation during changes.
The marker lives at /var/lib/proxmox-gpu-p2p/installer/pending.json; the
updated guard and service units refuse operation while it exists. Older
or unhooked deployments may not enforce this interlock; maintain external
start exclusion. History is retained under the same private directory.
Do not delete a marker or snapshots to bypass a refusal.

## 3. Configure and qualify separately

Follow [34-configuration.md](34-configuration.md),
[32-generator.md](32-generator.md), [20-build-rom.md](20-build-rom.md)
and [35-vm-guard.md](35-vm-guard.md). Verify that the local storage permits
snippets before attaching the hook. Do not overwrite another project's
hook or blindly replace existing raw VM arguments. Keep automatic starts
and HA disabled until the complete validation ladder passes. An existing
tracked configuration may already contain YES flags; installation does
not change them. Keep services disabled while reviewing it.

Use explicit manual ACS qualification and optional BAR recovery per
[36-acs-policy.md](36-acs-policy.md) and [37-bar-recovery.md](37-bar-recovery.md).
Recovery is needed only on some hardware and must be qualified separately.
Enable the ACS boot service only after manual qualification, with the
administrator-approved config and workloads stopped. Enable the BAR
recovery service only if explicitly necessary and independently qualified.
Use systemctl enable (not enable --now); test boot ordering in a controlled
reboot with autostart excluded, then check the actual state and validate
guests again. Do not use both a custom/legacy boot mechanism and these units.

The units require pve-cluster to be active (Requisite), order after local
filesystems and udev triggering, and order recovery before ACS and both
before pve-guests when scheduled. Neither pulls the other in. They are
oneshot services with bounded startup timeouts; no ExecStop restores
registers. RemainAfterExit records a successful invocation, not live
hardware health. Ordering is not success propagation; the managed hook
independently verifies current state. A failed optional recovery should
not prevent unrelated guests starting. A timeout cannot guarantee that
a kernel-blocked process or device operation has terminated.

After a controlled boot inspect both unit logs/status and run the
appropriate explicit --check operations before enabling managed guest
autostart. Keep in mind that rescan-ready is boot/config-bound and invalidated
by installer file transactions, and
the hook independently checks ACS and the sealed bundle.

## 4. Roll back or decommission

In a new maintenance window, stop all VMs and workloads and exclude
automatic starts/HA again. Disable and stop the project units; restore
ACS with the original config and installed helper, verify the result
and preserve recovery evidence. Do not delete the ownership registry
first. If PCI recovery is unresolved, stop and recover offline.

Restore ordinary VM configuration from the reviewed backups with the
supported PVE configuration interface, including firmware/args/PCI
assignments and hook references. Check both current and pending views.
Do not leave raw P2P topology/ROM arguments attached to an unguarded VM.
If removing a project-only hook, use qm set <VMID> --delete hookscript
only after the original ordinary VM configuration is restored. Restore
any pre-existing unrelated hook rather than deleting it. Review all VMs,
not only the registered owners. Keep the P2P ROM/bundle evidence; do not
boot with it accidentally.

```sh
sudo /usr/bin/python3 -I scripts/install-host.py status
sudo /usr/bin/python3 -I scripts/install-host.py rollback --maintenance
```

Rollback restores the immediately preceding tracked file snapshot (or
removes files that did not exist before the first tracked installation).
It never removes or overwrites the current administrator configuration.
It refuses file drift, active/enabled project units, remaining recognized
project hooks/raw args and unresolved recovery records. Repeat only after
review if an earlier file snapshot is needed. Do not re-enable legacy
tools blindly; legacy versions may lack current safety checks. Disable
authorization in the retained config only after successful ACS restoration;
review the original VM/config/ROM backups before reactivating anything.
Rollback does not restore PCI enumeration, driver binding, ACS, VM settings,
firmware or previous service enablement. These require separate verified
operator actions. A cold power cycle may be necessary for hardware recovery.

## 5. Interrupted transaction

Keep all workloads stopped, even across reboot. Inspect status and the
private transaction records. Resolve the maintenance preconditions above
(including removal of project VM arguments/hooks via supported PVE config
operations) before using the SAME reviewed installer revision:

```sh
sudo /usr/bin/python3 -I scripts/install-host.py recover --maintenance
```

Recovery restores the pre-install snapshot, or resumes the rollback
toward the preceding snapshot if a rollback was interrupted. It checks
that each nonconfig file still matches an approved before/after snapshot,
and refuses unexpected drift or corrupt backups. It validates the prior
transaction's snapshots before adopting its head, and can recover even
if an interruption occurred after the head update but before removal of
the pending marker. It preserves current configuration. If recovery refuses, do not edit hashes or delete the
marker; use independent backups and investigate offline. Preserve the
history and do not restart managed workloads until configuration,
hardware and all qualification steps have been reviewed.

The installer only detects the expected default paths and recognized
project argument/hook names; customized deployments, privileged writers
and unguarded starts remain outside its protection. No actual PVE
boot/install/rollback or physical PCI restoration is certified by
offline tests.
