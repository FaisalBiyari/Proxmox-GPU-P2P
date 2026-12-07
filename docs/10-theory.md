# 10 · Theory — BAR identity and switch-local peer routing

## The problem observed in the reference lab

A PCIe endpoint performing peer DMA issues transactions targeting a peer
memory address. The address presented to the physical fabric depends on
the GPU runtime and platform translation setup. PCIe switches route
addressed transactions using their downstream bridge windows. If a
guest-visible address does not correspond to the appropriate physical
resource, or ACS policy redirects traffic upstream, peer transactions
may traverse the root complex, be translated, fail, or use a different
transport. Runtime libraries can also choose host-staged copies rather
than direct peer DMA. These mechanisms differ across platforms; VFIO by
itself does not universally impose one path or bandwidth ceiling.

## The identity approach

- Preserve each device-memory BAR0's actual host-physical address in
  the guest PCI resource assignment.
- Match the planned guest bridge windows to the identity BARs and
  other required resources. Keep the real physical switch windows
  and the host BAR assignments consistent.
- On explicitly approved dedicated physical bridges, configure the
  reviewed ACS policy so the relevant redirects do not force peer
  traffic upstream.

The intended path lets the physical switch route a peer memory
transaction to the destination BAR without traversing the root complex.
Such traffic can bypass IOMMU translation and isolation, even with
IOMMU enabled. CPU-originated guest MMIO and DMA that reaches the
root complex use different platform translation mechanisms; do not
assume an identity BAR assignment alone makes every IOVA-to-physical
mapping identity. Treat the whole affected subtree as one trusted
domain. See [36-acs-policy.md](36-acs-policy.md).

Historical lab measurements showed increased raw peer bandwidth and
RCCL normalized bus bandwidth, consistent with the intended mechanism.
They do not prove the physical path of individual TLPs, the selected
DMA engine, or isolation. In particular, 11.44 GiB/s normalized allreduce
busbw is not a direct measurement of a PCIe wire. Establish actual
routing with independently reviewed route evidence, not a bandwidth
threshold alone. See [../COMPATIBILITY.md](../COMPATIBILITY.md).

## Why identity is applied to device memory

Device-memory BAR0 is the reviewed peer-memory target for the supported
AMD GPU design. It must match the physical address for this mechanism.
In the reference compute workload the doorbell BAR was CPU-accessed
MMIO, and its guest address did not have to equal the host BAR address:
the VFIO/KVM CPU MMIO mapping can target the actual physical resource.
It still must have the correct size/type, be properly mapped, and fit
inside its bridge window. This is a platform/workload assumption, not
a universal statement that no device ever performs peer doorbell access.

The generator selects disjoint aligned windows containing each fixed
BAR0 and its reviewed doorbell slot. It refuses unsolvable or unexpected
layouts rather than mirroring the entire physical map or inventing
resource sizes.

## Why the generated virtual switch matters

RCCL/NCCL select transports using the runtime's topology model as well
as capability checks and configuration. In the reference configuration,
four separate QEMU root ports were associated with host-staged SHM
and the generated sibling topology with P2P/IPC. This motivates the
current Q35 x3130/xio3130 deployment contract. Different runtime
versions may select different paths; environment tuning is not a
substitute for correct mapping or observed transport evidence.

The virtual switch is guest topology, not a physical routing device.
The real PCIe switch, assigned host BARs and ACS policy determine
whether local routing is physically possible. Validate the guest
identities, numerical results and actual collective channel evidence
before making transport claims.

## Why the firmware is patched

Linux may reassign PCI BARs when firmware's resource placement or
bridge windows are inconsistent or insufficient. Earlier attempts to
override QEMU-side config placement were associated with PSP failures
on the reference platform. The patched SeaBIOS allocator instead
validates a generated profile, reserves the intended aperture and
windows, and checks programmed registers. The guest verifier then
checks actual PCI registers, sysfs resource ranges and driver mappings.

The project does not require a modified host kernel for its design.
This is not a guarantee that every host/guest kernel, firmware,
QEMU, ROCm or hardware combination supports it. A passing simulated
firmware refusal test does not establish successful physical
initialization. Follow [49-hardware-qualification.md](49-hardware-qualification.md).
