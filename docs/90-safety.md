# 90 · SAFETY — read first, reread before experimenting

The shipped default configuration is inert. Follow
[34-configuration.md](34-configuration.md) before enabling anything.
The reference lab addresses and ROM are not portable defaults.

## Hard rules (each one learned the expensive way)
1. **NEVER write config space of a live, driver-bound (esp. vfio-bound) GPU**
   from the host with raw `setpci`. On AMD datacenter GPUs this can wedge the
   PSP kernel driver: `PSP load kdb failed!`, `psp reg (0x16080) wait timed
   out`. In earlier experiments warm reboot did not always recover devices;
   a controlled full chassis power cycle may be necessary. Repeated unsafe
   experiments were associated with persistent GPU failures. Preserve
   diagnostics and use the approved offline recovery plan.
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
5. **Verify before benchmark**: require the complete host bundle, firmware
   readback, current-boot guest identity, raw numerical, RCCL numerical and
   separate transport evidence gates in [40-validation.md](40-validation.md).
   Incorrect peer mappings can corrupt memory or access unintended devices;
   fast transfers alone prove neither correctness nor routing.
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
1. Unexpected bandwidth or transport → stop qualification and review the
   current map, ACS readback, runtime logs and matched baseline; do not
   change registers or routing policy under a running VM.
2. GPU initialization failure, `error -110` or doorbell diagnostics →
   investigate the actual BAR and bridge-window agreement and driver state.
   Rebuild/regenerate only after identifying the mismatch offline.
3. PSP timeouts, stuck processes or missing devices → stop additional GPU
   operations, preserve evidence and use the approved offline recovery plan.
   A cold power cycle may be necessary. Never force PCI removal to recover
   a blocked process.
4. If the host fails to boot, use the independent console and reviewed
   recovery path. Restore the known-good configuration with workloads
   stopped; do not discard outstanding recovery state to bypass refusal.

Follow [49-hardware-qualification.md](49-hardware-qualification.md) for the
explicit maintenance, evidence and restoration gates. Do not intentionally
induce missing BARs, illegal DMA or ownership violations to test the guard.
