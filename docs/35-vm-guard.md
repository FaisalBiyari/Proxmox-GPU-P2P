# 35 · VM ownership and pre-start guard

The guard is a host-local administrative interlock for trusted Proxmox hosts,
not a security boundary. GPU sets may run simultaneously when each PCI slot
has a unique owner and their physical upstream bridge chains are disjoint.
The guard does not require other correctly assigned VMs to be stopped.

## Configuration and migration

Follow [34-configuration.md](34-configuration.md) for explicit master
authorization, offline validation and migration. Use a root-owned regular /etc/gpu-p2p.conf (mode 0600 or 0644, not writable
by group/others). The guard reads literal shell-compatible assignments; it
does not execute or expand shell expressions. GPUS must be the exact union
of non-overlapping SET_* lists. Each set must have one OWNER_<VMID>, and
P2P_VMIDS must list exactly those owners. Use full domain:bus:slot.function
addresses for configuration. GPU_REGEX is matched against the sysfs
vendor:device ID for each configured GPU that is being started.

The historical two-set lab inventory is preserved in examples/reference-lab.conf;
the shipped default is empty.
Separate PCI functions in the same slot may not be assigned to different
VMs. The current guard accepts explicit native hostpci BDF lists (including
short addresses, semicolon lists and all-functions slots), and raw QEMU
-device vfio-pci,host=... arguments for ownership discovery. The supported
identity-ROM deployment requires the complete generated raw QEMU topology;
native hostpci is not accepted for managed startup by bundle validation.
Unresolved PCI mappings, mediated devices, custom QEMU -readconfig/-set
arguments and indirect VFIO assignments are refused rather than ignored.
All local VM configurations must be readable, including current and pending
views. A conflicting reservation is refused even if the other VM is stopped.
Do not change the ownership registry or device assignments while affected
VMs are active or starting.

The guard now requires the relevant GPU functions to be already bound to
vfio-pci. Do not detach a host GPU driver from an active workload. Arrange
VFIO binding while all affected workloads are stopped. The guard never
unbinds a driver, resets a GPU, or disables reset methods.

Linux reset_method is the standard interface. A nonempty value (or nonempty
legacy reset_available, if present) is refused. If reset_method is absent,
the reset attribute must also be absent. Missing/read-error conditions
elsewhere fail closed. This is a conservative preflight, NOT proof that
QEMU/VFIO/PVE cannot perform other reset operations. If your previously working
host is refused, record its actual reset interfaces and driver state and stop;
do not blindly disable reset methods or bypass the check.

## Install on Proxmox

Use the complete transactional host installer in [33-installation.md](33-installation.md).
Do not replace companion files individually on a live host. With all VMs
stopped and competing operations excluded, install the reviewed revision,
retain the original configuration, and generate, build, seal and verify
the per-VM bundle per [32-generator.md](32-generator.md).

After reviewing the existing VM hook (never overwrite an unrelated hook)
and confirming the default local storage allows snippets, register the
installed hook on each managed VM using the supported PVE interface:

```sh
qm set <VMID> --hookscript local:snippets/vm-guard.sh
```

Replace <VMID> with the registered owner ID. Custom storage needs a
separately reviewed manual migration. Do not manually invoke pre-start
on a running VM. An incomplete host installation transaction is an
independent refusal condition. Keep auto-start and HA excluded during
installation, qualification and rollback; older/unhooked VMs are
outside the installation interlock.

## Behavior and boundaries

The hook holds a host-wide exclusive lock during pre-start validation and the
ACS operation. The lock is released before QEMU starts; exclusive, static
ownership removes the race among cooperating VM starts without preventing
separate sets from running concurrently. Current and pending configuration
claims are checked for all local VMs, and live QEMU command lines are inspected
for devices retained after configuration edits. Failure to read the inventory,
status or a running process is a refusal. Host helper subprocesses use
fixed permitted executables, a minimal PATH/locale environment, closed
stdin and explicit exit/diagnostic/output checks. Unexpected stderr is
a refusal even if the command exits zero; investigate the actual PVE
diagnostic. This does not bound a kernel-blocked subprocess. The complete registered set must
be claimed. Before ACS, the hook verifies the root-owned deployment bundle
at /etc/proxmox-gpu-p2p/<VMID>, current host resources, both VM config views
and the sealed ROM digest. The hook computes a canonical digest of the
bounded parsed configuration and requires both the generator and ACS
helper to observe that same snapshot. Boot/configuration and recovery
readiness are rechecked around the helper calls, and the complete bundle
is verified again after ACS before permitting startup. Missing/stale data
or a failed post-ACS check fails closed; retain any ACS journal and recover
offline, not by automatically writing more registers. Generator verification
shares the ACS lock but does not acquire the already-held host lock.
The hook does not run qm showcmd (PVE may activate storage); explicitly inspect that in
maintenance. The ACS helper receives only this
VM's claimed GPUs, selecting its entire owner set rather than the whole
fleet. Shared upstream bridges remain refused. ACS approval, readback and
restoration are documented in [36-acs-policy.md](36-acs-policy.md).
When optional BAR recovery is enabled, the hook requires verified boot/config
readiness and checks the current BAR map. An incomplete recovery marker
blocks managed VM starts even if recovery is subsequently disabled.
See [37-bar-recovery.md](37-bar-recovery.md).

Register the hook on every VM that can claim these reserved PCI devices, and
do not use PCI hotplug, unguarded QEMU invocations, configuration changes
during starts or cluster migration/HA to evade the ownership policy. A hook
cannot enforce policy on an unhooked VM or protect against a privileged
administrator. Host-local locks do not coordinate different hosts.
The hook does not certify DMA isolation, firmware correctness, or live
hardware safety. See [90-safety.md](90-safety.md).

## Validate without hardware

```sh
bash -n hooks/vm-guard.sh
python3 -m unittest discover -s tests -p test_vm_guard.py -v
```

The tests use a temporary simulated PCI tree and mocked Proxmox/ACS commands.
They do not access actual PCI registers or alter a running VM. Actual hardware
qualification still requires idle GPUs, out-of-band recovery access and the
validation ladder in [40-validation.md](40-validation.md).
