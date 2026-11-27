# 10 · Theory — why VM P2P is broken and how identity fixes it

## The problem
- Guest GPU A wants to write GPU B's memory. It emits a PCIe write TLP with
  destination = **guest physical address (GPA)** of B's BAR.
- PCIe switches route by destination address against bridge windows.
- With stock firmware, B's guest BAR sits at some auto address (`0xe...`)
  that means nothing on the host fabric → the TLP must reach the **root port
  for VT-d translation**, then comes back down: "hairpin".
  Bandwidth ceiling = the uplink (x8 Gen3 ≈ 6.7 GiB/s; often worse).

## The identity trick
- Make the guest BAR0 address **equal the host-physical BAR0 address**.
- Now A's peer TLP destination matches B's downstream-port window as seen by
  the real PLX switch → routed **switch-local**, never up the uplink.
- VT-d still translates, but a GPA==HPA mapping is a non-event for the
  fabric: identity mapping passes through.
- Verified: 11.44 GiB/s measured through a wire that caps at 6.7 → local
  routing is the only physical explanation.

## Why BAR0 only
- **Device-memory BAR (BAR0)** = P2P destination → MUST be identity.
- **Doorbell BAR (BAR2 on AMD)** = CPU MMIO, never a P2P target → EPT/IOMMU
  maps whatever guest address to the real BAR → identity **not** required.
- This one insight is what unlocked 4-GPU support: guest bridge windows can
  be reshaped freely (disjoint, containing each BAR0 identity + a small
  doorbell slot), instead of mirroring host ranges 1:1 where gaps didn't exist.

## Why the virtual switch (x3130) is not optional
- RCCL/NCCL decide transport from the **guest-visible** PCI topology.
- 4 GPUs under 4 separate QEMU root ports = "host-bridge path" →
  `isAllDirectP2p=0` → transport `SHM` (host copies, ~1.3 GiB/s). No env var
  overrides that verdict.
- GPUs as siblings under one (virtual) switch → `via P2P/IPC`, real bandwidth.
- The virtual switch is QEMU topology fiction; the *real* routing physics
  come from identity + the physical PLX. One makes drivers cooperate, the
  other makes packets fast.

## Why firmware (SeaBIOS) and not QEMU
- The Linux kernel relocates BARs to fit whatever bridge windows **firmware**
  left it. If windows don't cover the identity range, kernel re-assigns →
  identity gone (silently; resources disagree with config space).
- QEMU-side config patches made firmware *lie* about placement (register vs
  struct inconsistency) → PSP firmware wedge on that platform. Firmware must
  be **self-consistent**: patched SeaBIOS computes placements natively, so
  its tables, its register writes and the kernel's view all agree.
