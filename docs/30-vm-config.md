# 30 · VM & host configuration

## Prereqs (host)
- Start with the inert template and [34-configuration.md](34-configuration.md).
  Review and populate the actual host configuration, not the lab addresses.
- Confirm the platform IOMMU is enabled and functional. Inspect the existing
  host boot configuration, kernel logs and IOMMU groups (`DMAR` on Intel,
  `AMD-Vi` on AMD). Do not copy kernel command-line flags between platforms;
  this guide does not require a particular pass-through/default-domain mode.
  IOMMU enablement does not preserve isolation when ACS redirects are relaxed.
- GPUs' BAR0 and doorbell BARs **assigned and valid** (`cat /sys/bus/pci/devices/*/resource`
  line 1 for each; none may be `0x0`).
- **Firmware BAR quirk**: some platforms (our Mac Pro 2019) leave the switch
  chain's BARs unassigned at cold boot. Optional recovery is disabled by
  default and requires explicit per-set manifests and expected BAR maps.
  Follow [37-bar-recovery.md](37-bar-recovery.md) with all VMs stopped.
- A PCI rescan may reinitialize ACS and invalidate its saved journal.
  Recover before applying ACS; restore any existing ACS state first.
  Enabled recovery requires verified boot-local readiness before ACS and
  managed VM startup.
- No project-specific host kernel patch is required by the design. Record
  the exact host and guest kernels and drivers; physical compatibility is
  not implied by an unmodified kernel. See [../COMPATIBILITY.md](../COMPATIBILITY.md).

## Generate your config

Follow [32-generator.md](32-generator.md) to generate a complete per-VM
bundle using the registered owner set, reviewed guest physical address
width and reserved-memory bound. The solver checks aligned doorbell
placements and nonoverlapping windows; it refuses unsolvable layouts.
Build and seal the ROM, then verify both VM configuration views and the
effective QEMU command before startup.

## VM args (what the generator emits, and why each piece)
- `-bios .../seabios-p2p-<VMID>.bin` — reviewed set-specific ROM
- `-global q35-pcihost.pci-hole64-size` — reserve the profile aperture.
  Firmware sets the start; upstream QEMU exposes that property as read-only.
  Verify actual QEMU/ACPI behavior.
- `-device x3130-upstream` + `xio3130-downstream` ×N + `vfio-pci,bus=dspN` —
  the virtual switch (theory: docs/10; check explicit chassis collisions with
  the maintenance-only effective-command check in [32-generator.md](32-generator.md))
- `rombar=0` on each vfio device — the reviewed compute-only deployment
  disables the guest expansion ROM BAR; other devices or display workloads
  may require different handling.
- `-debugcon file:/var/log/proxmox-gpu-p2p/vm-<VMID>.log -global isa-debugcon.iobase=0x402` —
  ROM decision log; the cheapest verification you will ever get.

## ACS policy (host)
Follow [36-acs-policy.md](36-acs-policy.md) for explicit per-set bridge
approval, security opt-in, dry-run, readback and restoration. Never use
this technique for mutually untrusted tenants.

## Ownership guard (before starting a VM)
Install and register both hook components according to [35-vm-guard.md](35-vm-guard.md).
Configure a unique owner per GPU set and pre-bind the GPU functions to vfio-pci
with workloads stopped. The guard refuses unsafe or ambiguous starts; it does
not detach host drivers automatically. The generated raw QEMU topology is the
intended deployment shape (physical qualification pending); native PCI mappings/hotplug are not qualified.

## Guest
- Linux with amdgpu. Follow [41-guest-identity.md](41-guest-identity.md)
  for the reviewed version-2 manifest, independently recorded host digest
  and current-boot verification report. Require exit 0 and
  `VERIFY-IDENTITY: PASS` before peer or collective qualification.
- Use the reviewed ROCm/PyTorch/RCCL stack and validate the actual runtime,
  visibility and transport configuration. `NCCL_P2P_DISABLE=0` alone does
  not establish P2P support. Follow [44-rccl-validation.md](44-rccl-validation.md)
  and [46-vllm-serving.md](46-vllm-serving.md).

## What NOT to do
- Don't hand-edit addresses from forum posts / another machine's sysfs — the
  generator or nothing. (Digit-count mistakes are the #1 killer in this
  space; our own campaign tripped on a missing zero twice.)
- Don't chase `AtomicOpsCap` through the emulated switch (it isn't modeled);
  run plain RCCL. Custom all-reduce add-ons that assume SM atomics to peer
  memory may not route — docs/50 has the symptom.
