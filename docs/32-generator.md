# 32 · Generate and verify a per-VM deployment bundle

The generator reads Linux PCI sysfs and the root-owned ownership
configuration. It never writes PCI registers, rebinds drivers, changes
ACS, edits VM configuration, or installs firmware. It creates a new
private directory; existing bundles are never overwritten. Generation
and ROM sealing require the selected VM stopped. Stop all affected
workloads, prevent concurrent configuration edits, PCI changes and VM
starts, and retain console access throughout maintenance.

## Required inputs

Populate /etc/gpu-p2p.conf using [34-configuration.md](34-configuration.md).
The specified GPU list must exactly match the VM's complete registered
owner set. The generator supports 2–8 GPUs per set, one GPU function per
physical PCI slot. Addresses must be full lowercase domain:bus:slot.function
BDFs. The devices must share an upstream bridge, and separate owner sets
must have separate physical chains. This is not DMA isolation.

Each GPU needs assigned, aligned, power-of-two 64-bit prefetchable BAR0
and doorbell BARs (index 2 by default; use --db-bar for reviewed variants).
Both upper BAR halves must be empty resource entries. Unexpected additional
prefetch BARs, invalid IDs/classes, unassigned resources, overlapping physical
memory BARs, foreign IOMMU group members and host GPU drivers are refused.
The optional --db-size is an exact binary-size assertion, never a guessed
fallback. BAR0_SIZE_STR, if set, is enforced; any approved recovery map must
match. Mixed BAR sizes are supported by the solver when allowed by the
configuration. Physical qualification is still required.

The operator must supply the reviewed guest physical address width and a
conservative exclusive end of guest RAM/reserved memory, including memory
hotplug and other reserved regions. The width is the QEMU guest's effective
width, not the host CPU's maximum. Use at least 4 GiB plus the maximum
configured guest RAM, and a higher bound if the actual QEMU reserved-memory
layout requires it. The planner caps high MMIO at 44 bits to respect the
pinned SeaBIOS limit. The firmware independently checks actual guest
address width and firmware-reported reserved memory. Do not assume a
44-bit guest merely because the host supports it.

## Generate

Install the companions as documented in [35-vm-guard.md](35-vm-guard.md).
Create the deployment directories with root ownership and no group/world
write permissions. Use a reviewed VMID, actual GPU BDFs and measured guest
bounds. The following uses placeholders, not hardware defaults:

```sh
install -d -o root -g root -m 0700 /etc/proxmox-gpu-p2p
install -d -o root -g root -m 0755 /var/lib/vz/template/qemu
install -d -o root -g root -m 0700 /var/log/proxmox-gpu-p2p

/usr/bin/python3 -I /usr/local/sbin/gen-vm-args.py \
  --vmid <VMID> --gpus <comma-separated-full-BDFs> \
  --guest-phys-bits <reviewed-bits> \
  --guest-reserved-end <reviewed-exclusive-byte-address> \
  --output-dir /etc/proxmox-gpu-p2p/<VMID>
```

The reserved end can be decimal bytes or a 0x-prefixed hex address.
Default ROM and log names are per-VM. Override using --rom and --debug-log
only with absolute canonical paths ending in -<VMID>.bin and -<VMID>.log.
Use root-controlled directories without symlinks or writable ancestors.
Select --chassis-start and optionally --upstream-slot after reviewing the
existing VM topology. The default chassis start is 41, not a guarantee that
those numbers are free.

The solver sorts devices by physical BAR0, enumerates at most 256 aligned
before/after doorbell combinations, checks non-overlapping 1 MiB-granular
downstream windows, and chooses the smallest aligned power-of-two aperture
then smallest window span. --extra-high-mmio (default 1G, 0 allowed) reserves
minimum tail space for other high MMIO; increase it if the guest requires
more. The requested headroom does not prove that all other high resources
fit after their own alignment; the firmware verifies actual resources.

| File | Purpose |
|---|---|
| profile.json | Exact versioned firmware profile |
| p2p-profile.h | Compiled header for the pinned patch |
| qemu-args.txt | Complete generated raw QEMU args |
| host-map.json | Physical BDF/order, PCI IDs, resources, topology, guest constraints and deployment paths |
| guest-expected.json | Version-2 guest manifest: VMID, PCI identities, subsystem IDs, aperture, BARs and bridge windows |
| verify-identity.args | Manifest filename and independently reviewed SHA-256 for guest verification |
| ownership.conf | Review-only ownership snapshot; never install as the live config |
| SHA256SUMS | Hashes of the generated files |

Review these together. The ownership snapshot intentionally does not enable
ACS or recovery. Do not commit populated host bundles to Git. The bundle
contains no generic ROM. Host-map metadata is not a cryptographic proof
of GPU hardware identity.

## Build, seal and verify

Follow [20-build-rom.md](20-build-rom.md) to build a fresh set-specific ROM
using profile.json. Check the compiled header matches p2p-profile.h. Install
the reviewed binary at the exact ROM path with root ownership, mode 0644,
and retain the old image for rollback. Create the ROM digest record once:

```sh
/usr/bin/python3 -I /usr/local/sbin/gen-vm-args.py --vmid <VMID> \
  --seal-rom /etc/proxmox-gpu-p2p/<VMID>
```

This records the exact 256 KiB deployed image hash; it does not establish
its source, signature or hardware qualification. Never seal a CI synthetic
test image or an unknown binary. Keep the build report and source evidence
with the deployment.

Configure the stopped VM to use SeaBIOS and explicit Q35, set explicit
memory within the reviewed guest bound, and use the generated raw args
exactly. Back up the old config; do not blindly replace unrelated custom
arguments. Native hostpci, extra raw arguments and additional functions
under the virtual switch are not supported by this bundle contract.
Check the effective command during maintenance:

```sh
/usr/bin/python3 -I /usr/local/sbin/gen-vm-args.py --vmid <VMID> \
  --verify-bundle /etc/proxmox-gpu-p2p/<VMID> --check-vm --check-effective-command
```

The effective-command check runs qm showcmd, which may activate storage
volumes in PVE. It does not start the VM. The checker compares managed
device arguments, BIOS/debugcon/global options and explicit chassis
numbers. It is not an exhaustive simulation of bus enumeration, implicit
chassis allocation or QEMU resource mapping; actual firmware and guest
validation remain required.

With --verify-bundle alone the generator reconstructs the exact bundle
from live sysfs/config and compares all files, including checksums.
--check-vm additionally checks current and pending VM configs, ROM digest,
memory bound and log path. The pre-start hook requires this latter check
before ACS, without qm showcmd. A stale or missing bundle, changed ROM,
or mismatching configuration is refused. Re-generate and review offline
if hardware/config changes; back up and move the old directory rather
than deleting evidence or editing hashes to bypass refusal. The check
is not a lifetime lock; no concurrent edits, migrations or hotplug.

Existing pre-v2 deployment bundles must be regenerated and reviewed with the
VM stopped; the guard deliberately refuses stale bundles. Retain previous
working configuration and ROM for rollback. See [41-guest-identity.md](41-guest-identity.md).

Before boot, review the entire safety ladder, start only after appropriate
authorization and VFIO/ACS preflight, and validate all guest resources and
numerical P2P correctness. The guest verifier checks the complete generated guest manifest;
the version-2 manifest and its host-recorded digest are required; see [41-guest-identity.md](41-guest-identity.md).

## Offline regression tests

```sh
python3 -m unittest discover -s tests -p test_gen_vm_args.py -v
```

Tests use synthetic PCI trees, generated artifacts and mocked PVE commands.
No actual host PCI or GPU changes are performed.
