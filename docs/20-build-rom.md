# 20 · Build the identity ROM

## Scope

Base: SeaBIOS upstream `b52ca86e094d19b58e2304417787e96b940e39c6`.
The patch validates a host-specific profile, reserves the switch window
in the allocator, plans other high PCI resources outside it, and reads
back programmed BARs and bridge windows. The default ROM has identity
placement disabled. Historical lab results are not qualification of this
new firmware revision.

## Generate on the actual Proxmox host

Follow [32-generator.md](32-generator.md) to generate the complete reviewed
per-VM bundle in /etc/proxmox-gpu-p2p/<VMID>. Use the actual registered owner
set, assigned BARs and reviewed guest memory constraints. Keep profile.json,
p2p-profile.h, host map and QEMU arguments together. Do not guess metadata.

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

Compare the compiled header against the generated bundle's p2p-profile.h.
Do not hand-edit unified diff hunks. The compiler validates profile schema,
range alignment, overflow, containment and overlap before emitting a
separate header. Serial configuration and compilation address the observed
missing output-directory failure. Save the exact profile, source, patch,
config, toolchain versions and hash. A successful build is not proof of
reproducibility. A changed generated-header notice changes the deployment
bundle digest; regenerate/review with the current generator and rebuild or
verify the reviewed ROM evidence before sealing. Never bypass bundle checks.

## Source distribution

The firmware patch is LGPL-3.0-only; original tools are MIT. Keep the
upstream COPYING, COPYING.LESSER and individual file notices intact.
See [LICENSING.md](../LICENSING.md) and
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) for the distribution
requirements. A binary requires the corresponding source of that exact
build. Keep the complete modified source, normalized .config, exact
profile/header, generator, build instructions and relevant build metadata.
The CI packaging script is limited to the disabled and synthetic test
variants; it is not a host-specific release packager. CI source archives
are built and validated separately for both variants, and uploaded with
binaries only to the private repository for review. Do not publish a
host-specific ROM/profile or historical release asset without review.

## Qualification

CI builds both the inert default and a synthetic enabled profile twice
from separate clean exports using the same toolchain and normalized
configuration. It compares exact 256 KiB ROM hashes, captures the exact
package bytes, and independently reconstructs the patched source from
every pinned upstream Git blob and the reviewed project commit. It
compares the regenerated headers, complete notice inventory and both
normalized configs; records package/runner versions and emits a
commit-bound evidence manifest only after verification.
It also tests the profile compiler and boots test images under QEMU.
See [RELEASE.md](../RELEASE.md) for independent evidence verification and
historical cleanup. The local host-specific build above is not the CI-only
clean-export workflow; retain its exact build metadata separately. These artifacts
are test-only, not deployable hardware-qualified firmware. The synthetic
profile must never be used with real GPUs. The historical release asset
is not a generic deployment ROM.

With affected workloads stopped and console access, retain the previous
working ROM and config for rollback. Install only a reviewed host-specific
ROM at its unique configured path. Seal the ROM digest and verify the
bundle and both VM configuration views per [32-generator.md](32-generator.md).
Match the exact generated topology.
Firmware determines the high aperture start; upstream QEMU exposes
pci-hole64-start as read-only. Verify actual PVE/QEMU resource and ACPI
behavior with the matching configurable pci-hole64-size.

Use the generated per-VM debugcon path and a fresh log. Require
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
