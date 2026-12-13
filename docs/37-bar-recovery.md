# 37 · Optional PCI BAR recovery

## Risk and scope

Some firmware (including the reference Mac Pro 2019 lab) may leave large
GPU BAR0 resources unassigned after cold boot. This optional workaround
removes one explicitly approved PCI bridge subtree, then rescans its exact
parent PCI bus. It is not a general PCI repair tool. Linux removes the
bridge and every descendant, and a parent-bus rescan can also discover
other devices. The tool never uses the machine-wide PCI rescan attribute.
Removal/re-enumeration may reset or disrupt hardware, alter resources or
trigger driver probing. It cannot be made risk-free.

Only use a trusted, dedicated host, in a maintenance window with physical
or out-of-band recovery access. Stop ALL local VMs and GPU workloads,
disable automatic VM starts/HA/hotplug, and exclude concurrent PCI changes
and out-of-band writers. Do not remove a subtree containing boot devices,
network adapters, storage, host-display GPUs or other foreign endpoints.
The tool does not coordinate cluster/HA or unguarded starts. It cannot prove
that every possible host or kernel consumer is idle.

## Install and review

Install the complete host companion set using [33-installation.md](33-installation.md).
Keep both optional services disabled during preparation. Installation does
not authorize PCI changes or configure recovery manifests.

The old BAR0_ROOTPORT setting alone no longer authorizes any operation.
Recovery is disabled by default. Discover the actual target root/switch
bridge using the host's PCI tree, not copied addresses:

```sh
lspci -D -t
gpu-p2p-bars-rescan.sh --discover --port <reviewed-full-bridge-BDF>
```

Discovery is read-only with respect to PCI. Review EVERY listed PCI function.
For each affected owner set, configure these literal values in the
root-owned /etc/gpu-p2p.conf:

```sh
BAR_RESCAN_ENABLED="NO"
BAR_RESCAN_PORT_SET_A=""
BAR_RESCAN_DEVICES_SET_A=""
BAR_RESCAN_EXPECTED_SET_A=""
# Optional second set: same three fields ending in SET_B.
```

PORT is a full lowercase bridge BDF. DEVICES is the space-separated exact
manifest of the bridge AND all its descendants, including intermediate
bridges and auxiliary GPU functions. EXPECTED is a space-separated list
of GPU-BDF=0xBAR0-base entries for every GPU in that set. Use the reviewed
host BAR addresses from a previously successful enumeration / matching
identity ROM, not inferred addresses or another host's examples.
BAR0_SIZE_STR is the exact binary BAR size (e.g. 32G); it must be a power
of two. Configure only sets requiring this workaround; each manifest must
contain exactly its own GPUs and supported same-vendor GPU audio auxiliary
functions, and no foreign endpoints (including other multifunction device
classes). A missing entire device or changed already-assigned BAR map
requires manual review, not automatic removal. The exact manifest,
expected addresses and nonoverlap are validated before writes.

Preconfigure persistent VFIO binding using the appropriate supported host
mechanism, with workloads stopped. Before removal the endpoints must be
vfio-pci-bound or unbound; after re-enumeration ALL affected endpoints must
be bound to vfio-pci. The tool never unbinds, forces driver_override,
probes drivers, writes GPU config registers or explicitly resets devices.
If ordinary driver probing binds a host driver instead, qualification fails.
Boot VGA, active SR-IOV, foreign IOMMU group members and unexpected bridge
drivers are refused.

When the reviewed config is complete, change BAR_RESCAN_ENABLED to YES.
Dry-run may be performed before master activation, but apply/check require
P2P_ENABLED=YES; see [34-configuration.md](34-configuration.md).
If ACS was previously applied, restore the recorded ACS state before
removing any PCI devices; the recovery tool refuses a nonempty ACS journal.
Keep affected VMs stopped and prevent concurrent starts throughout.
Run:

```sh
gpu-p2p-bars-rescan.sh --dry-run
gpu-p2p-bars-rescan.sh
gpu-p2p-bars-rescan.sh --check
```

Dry-run prints planned scope without PCI writes. If all expected BARs are
already assigned and VFIO binding is correct, apply is a no-op on PCI and
records verified readiness, but still requires the maintenance idle checks.
If BAR0 is genuinely unassigned (including
zero-padded sysfs values), one remove/rescan attempt per affected set is
allowed. The tool preflights all configured targets, checks local VM status,
QEMU processes (including executable symlinks), and open VFIO/IOMMU
device descriptors. Missing evidence from a live process refuses the
operation. Require an active pve-cluster and actual pmxcfs mount.
Recheck stopped status and VM inventory, boot/configuration, and the
complete PCI plan after writing the pending attempt marker and before
any removal. Compare the exact bounded private pending bytes to the
captured per-attempt record before and after each operation. A changed
or missing marker is a refusal; preserve altered evidence and attempt
to restore a missing marker from the captured record. Repeat idle,
boot/configuration and full PCI resource checks before and after the
ready write and final pending removal. No-op apply also checks its
complete resource snapshot at publication boundaries.
It uses the specific parent bus's sysfs rescan attribute, not /sys/bus/pci/rescan.
If removal fails after being attempted, it tries the same parent rescan
once, then fails. Both failure diagnostics are preserved if that rescan
also fails. There is no repeated remove/rescan loop or global fallback.

After each attempt, verify the complete PCI inventory, device IDs,
physical paths and every affected BAR0 address and size, and VFIO binding.
A changed BDF, missing/extra device, persistent zero BAR, altered identity
map, or host-driver binding fails closed. Even a successful run is not proof
that all unrelated resource windows remained unchanged over time. The
software compares the complete observed resource/binding/group snapshot
outside the affected subtree; inspect the host and revalidate the
firmware/guest P2P mapping.

## Recovery interlock

Before removal, a root-only boot-local marker is atomically written:
 /run/proxmox-gpu-p2p/rescan-recovery.json
The marker remains if removal, re-enumeration, or postflight fails, or the
process is killed. ACS apply/restore and managed VM startup refuse while
the marker exists, even if recovery is subsequently disabled. Never
delete it just to start a VM. Preserve it for diagnosis; investigate
offline with console access. A cold power cycle and complete verification
may be required. The marker is volatile across reboot.

Successful apply, including the no-op path, creates a boot/config-bound
rescan-ready.json record. When recovery is enabled, managed VM startup
and ACS application require that record and recheck the expected BAR0
values. Any changed relevant configuration or reboot requires fresh
qualification. The readiness reader refuses duplicate keys, changing,
oversized or nonprivate records. Apply invalidates old readiness before
preflight; disabled apply and installer file transactions invalidate it
as well. Late drift, changed evidence, or a final publication/unlink
sync failure attempts to restore missing pending evidence and invalidate
ready. The marker reader uses bounded nonblocking stable descriptors
and checks exact bytes rather than reopening and parsing arbitrary
pending JSON. If the filesystem cannot sustain
these operations, keep the host offline: the interlock may itself be
unreliable. Dry-run and check never issue PCI writes or establish readiness.

## Boot integration

Enable the installed optional systemd unit ONLY after a maintenance-window
test and explicit opt-in, following [33-installation.md](33-installation.md). It runs after local-fs, udev trigger and the
PVE configuration filesystem, before ACS and pve-guests. The ACS service
and hook independently enforce recovery readiness when enabled; they do
not automatically start the recovery unit. This avoids an implicit
destructive dependency. An unsuccessful optional recovery must not
disable unrelated non-P2P guests. When recovery is disabled and no failure
marker exists, ordinary managed VM preflight does not require readiness.

Do not run PCI recovery concurrently with VM starts or active workloads.
The recovery uses the same host lock as the hook, then the ACS lock, but
locks do not span the full QEMU lifetime or prevent privileged bypass.
Hardware qualification of this workaround and of restored switch-local
P2P performance is mandatory.

## Tests

```sh
python3 -m unittest discover -s tests -p test_bar_recovery.py -v
```

Synthetic PCI/process trees, mocked removal/rescan calls and filesystem
fault injection; no physical hardware writes. Process and PCI snapshots
are not atomic and do not prevent noncooperating VM starts or privileged
writers. The pending record remains boot-local, not persistent across
reboot; preserve it before any approved power cycle.
