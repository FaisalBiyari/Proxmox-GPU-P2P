# 90 · SAFETY — read first, reread before experimenting

The shipped default configuration is inert. Follow
[34-configuration.md](34-configuration.md) before enabling anything.
The reference lab addresses and ROM are not portable defaults.

## Hard rules (each one learned the expensive way)
1. **NEVER write config space of a live, driver-bound (esp. vfio-bound) GPU**
   from the host with raw `setpci`. On AMD datacenter GPUs this can wedge the
   PSP kernel driver: `PSP load kdb failed!`, `psp reg (0x16080) wait timed
   out`. A **warm reboot does not heal it** — full chassis power-cycle
   (SMC off/on) is required. Some GPUs did not come back from repeated
   experiments at all (parked permanently).
2. **Do not reset affected GPUs.** The guard refuses enabled Linux
   `reset_method` entries, ambiguous reset interfaces, and nonempty legacy
   `reset_available` (if present). It requires existing vfio-pci binding and
   never unbinds host drivers or changes reset settings. This is not a guarantee
   against resets by QEMU/VFIO/PVE.
3. **One owner per GPU set/PCI slot, always.** Separate sets may run concurrently
   only with disjoint upstream bridge chains. Register the guard on every VM
   that can claim reserved devices, and do not change ownership while starting
   or running VMs. See [35-vm-guard.md](35-vm-guard.md) for scope and limits.
4. **Every host reboot**: apply the explicitly approved ACS policy with
   affected VMs stopped, and verify using `acs-clear.sh --from-conf --check`.
   Never assume a universal control word. See [36-acs-policy.md](36-acs-policy.md).
5. **Verify before benchmark**: `verify-identity.sh` + `peer3` `wrong=0`.
   A mis-mapped identity BAR still produces fast copies — of your data, into
   nowhere (or the wrong GPU). Bandwidth alone proves nothing.
6. **BIOS/firmware quirks**: some platforms refuse BAR assignment under hot
   ports at cold boot (optional recovery; see [37-bar-recovery.md](37-bar-recovery.md)). Others lock BAR sizes —
   check `lspci -vv` Resource Status windows are all `[size=...]` assigned.

## Risk surface of this repo's artifacts
- Patched SeaBIOS: requires an explicit reviewed profile. The default ROM
  has identity placement disabled. Enabled firmware refuses inconsistent
  guest topology, BAR size/type, address plan or readback. This reduces risk
  but does not establish host identity or hardware safety. A wrong map can
  misroute DMA or wedge devices; never bypass refusal. See
  [20-build-rom.md](20-build-rom.md).
- ACS clear: deliberately relaxes PCIe isolation. Peer DMA may bypass the
  root complex and IOMMU. IOMMU enablement and reported groups do not make
  this safe for untrusted tenants. Treat each affected subtree as one trusted
  domain. Explicit opt-in, dedicated bridge allowlists, verified writes and
  a recovery journal are required. See [36-acs-policy.md](36-acs-policy.md).
- PCI recovery: explicitly opt-in, exact per-set subtree manifests, stopped
  VMs, reviewed BAR maps and parent-bus rescan only. Removal may disrupt
  hardware or trigger driver probing; no automatic unbind/reset or global
  rescan. Failures block managed starts. See [37-bar-recovery.md](37-bar-recovery.md).

## Recovery ladder (when something is wrong)
1. Wrong bandwidth but works → check ACS (rule 4), then verify (rule 5).
2. GPU won't bind in guest, `error -110` / doorbell messages → BAR2 slot
   outside window → regenerate (gen-vm-args.py), rebuild ROM.
3. `PSP kdb` / `timed out` in guest dmesg → cold power-cycle the host
   (plan for it: out-of-band console or physical access).
4. Host won't boot after cmdline/BIOS changes you made → that's on you; keep
   IPMI/serial access during experiments.
