# 90 · SAFETY — read first, reread before experimenting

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
4. **Every host reboot**: re-run `scripts/acs-clear.sh` (or your unit) and
   confirm `0x0001` before trusting benchmarks; platform events re-latch ACS
   at unpredictable times. A stale ACS costs ~60 % bandwidth *silently*.
5. **Verify before benchmark**: `verify-identity.sh` + `peer3` `wrong=0`.
   A mis-mapped identity BAR still produces fast copies — of your data, into
   nowhere (or the wrong GPU). Bandwidth alone proves nothing.
6. **BIOS/firmware quirks**: some platforms refuse BAR assignment under hot
   ports at cold boot (we rescan; see 30-vm-config). Others lock BAR sizes —
   check `lspci -vv` Resource Status windows are all `[size=...]` assigned.

## Risk surface of this repo's artifacts
- Patched SeaBIOS: moves BAR placement. If your tables are inconsistent
  (window doesn't contain its BAR), the kernel relocates → performance bug,
  **not** a wedge. The wedge class above only needs out-of-band `setpci`.
- ACS clear: opens DMA-revalidation across the listed chain — standard VFIO
  trade-off. Apply to the GPU switch chain only, not the whole host, and
  understand: any passed-through device on that chain can DMA to its
  siblings. Segment your threat model accordingly (lab vs production).
- PCI rescan unit: removes/re-adds a root-port subtree at boot. Scoped to
  `BAR0_ROOTPORT`; do not point it at buses carrying boot/storage devices.

## Recovery ladder (when something is wrong)
1. Wrong bandwidth but works → check ACS (rule 4), then verify (rule 5).
2. GPU won't bind in guest, `error -110` / doorbell messages → BAR2 slot
   outside window → regenerate (gen-vm-args.py), rebuild ROM.
3. `PSP kdb` / `timed out` in guest dmesg → cold power-cycle the host
   (plan for it: out-of-band console or physical access).
4. Host won't boot after cmdline/BIOS changes you made → that's on you; keep
   IPMI/serial access during experiments.
