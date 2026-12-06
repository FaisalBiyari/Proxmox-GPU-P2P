# 20 · Build the identity ROM

## Scope

Base: SeaBIOS upstream `b52ca86e094d19b58e2304417787e96b940e39c6`.
The patch validates a host-specific profile, reserves the switch window
in the allocator, plans other high PCI resources outside it, and reads
back programmed BARs and bridge windows. The default ROM has identity
placement disabled. Historical lab results are not qualification of this
new firmware revision.

## Generate on the actual Proxmox host

With the affected VMs stopped, review the host ownership and topology.
Use assigned, verified 64-bit prefetchable BARs and exact metadata:

```sh
python3 scripts/gen-vm-args.py --gpus <comma-separated-full-BDFs> \
    --vmid <VMID> --profile-out profile.json \
    --rom /var/lib/vz/template/qemu/seabios-p2p-<VMID>.bin
```

Replace placeholders. Keep the profile, matching arguments and host GPU
order together. Use separate profiles and ROM paths for each owner set.
The generator has a new interface; full generator qualification is a
separate correction. Do not guess BAR sizes or reuse another host's map.

## Build

Install build-essential, python3, uuid-dev and git. In a fresh directory:

```sh
git clone https://github.com/coreboot/seabios.git
cd seabios
git checkout --detach b52ca86e094d19b58e2304417787e96b940e39c6
git apply --check /path/to/Proxmox-GPU-P2P/patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch
git apply /path/to/Proxmox-GPU-P2P/patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch
python3 /path/to/Proxmox-GPU-P2P/scripts/compile-rom-profile.py /path/to/profile.json --output src/fw/p2p-profile.h
cp /path/to/Proxmox-GPU-P2P/patches/seabios/seabios-p2p.config .config
make PYTHON=python3 -j1 olddefconfig
make PYTHON=python3 -j1 out/autoconf.h
make PYTHON=python3 -j1
sha256sum out/bios.bin
```

Do not hand-edit unified diff hunks. The compiler validates profile schema,
range alignment, overflow, containment and overlap before emitting a
separate header. Serial configuration and compilation address the observed
missing output-directory failure. Save the exact profile, source, patch,
config, toolchain versions and hash. A successful build is not proof of
reproducibility.

## Qualification

CI builds both the inert default and a synthetic enabled profile, tests
the profile compiler and boots the test images under QEMU. These artifacts
are test-only, not deployable hardware-qualified firmware. The synthetic
profile must never be used with real GPUs. The historical release asset
is not a generic deployment ROM.

With affected workloads stopped and console access, retain the previous
working ROM and config for rollback. Install only a reviewed host-specific
ROM at its unique configured path. Match the exact generated topology.
Firmware determines the high aperture start; upstream QEMU exposes
pci-hole64-start as read-only. Verify actual PVE/QEMU resource and ACPI
behavior with the matching configurable pci-hole64-size.

Use a fresh per-VM debugcon log (set a unique log path). Require
`PCI: P2P PASS: fixed allocation and readback complete`, compare all
fixed BARs and bridge windows against the profile and check for
`P2P REFUSE` or `P2P DISABLED`. Missing PASS or a mismatch is a failed
P2P startup. Firmware refusal halts the guest instead of falling back.
Stop and investigate; never bypass it. Follow all steps in
[40-validation.md](40-validation.md) before running workloads.

## Limits

The accepted topology is Q35 with x3130 upstream on the root bus, xio3130
downstream ports on bus 1 slots 0..N-1, and GPU slot/function 0 on buses
2..N+1. Extra functions and unlisted prefetch resources in the subtree
are refused. Other root high resources must fit in the remaining
aperture. The aperture must fit the firmware physical-address limit and
not overlap firmware-reported RAM/reserved memory. Unsupported layouts
require a reviewed change, not disabling checks. Firmware cannot verify
the host physical BAR map or distinguish identical-model GPUs swapped
on the host. Host and guest identity verification remain mandatory.
