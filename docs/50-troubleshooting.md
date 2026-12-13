# 50 · Troubleshooting — symptom → cause → fix

- **Bandwidth ≈ 4.9–6 GiB/s (hairpin rate) but everything "works"**
  → Possible ACS redirect or transport/baseline change, not a unique diagnosis.
  Use the installed ACS manager with the relevant --gpus
  scope and --check. Stop affected VMs before reapplying; review topology
  with --discover. Never force a control value or discard recovery state.
  See [36-acs-policy.md](36-acs-policy.md).
- **RCCL channel evidence reports SHM/NET or indirect transport** → inspect
  the guest topology, identity ROM, host ACS state, RCCL environment and
  version. Do not force a transport to bypass a failure. See
  [44-rccl-validation.md](44-rccl-validation.md). Missing or unfamiliar logs
  are inconclusive, not proof of SHM fallback.
- **`-110` / "writing beyond doorbell aperture" / ring test failed**
  → Possible doorbell mapping/window mismatch; other driver/firmware faults
  can produce similar symptoms.
  Regenerate the complete bundle with gen-vm-args.py; check the actual BAR
  metadata and reviewed guest aperture bounds per docs/32-generator.md.
- **`PSP load kdb failed` / `psp reg (0x16080) wait timed out`**
  → Possible firmware inconsistency, mapping error or out-of-band writes.
  Stop workloads and preserve diagnostics. Use the approved offline recovery
  plan; a cold power cycle may be necessary. Verify the exact build evidence.
- **Guest boots, kernel resources ≠ identity (relocated `0x38xx...`)**
  → verify the set-specific ROM and profile against the host and guest.
  Check firmware PASS/refusal and guest resources; logs alone do not prove
  host identity.
- **`Can't add chassis slot, error -16`** on `qm start`
  → pcie chassis number collision with PVE's own pci-bridge `chassis_nr`.
  With the VM stopped, inspect the effective command using the maintenance
  check in [32-generator.md](32-generator.md). Review free chassis numbers;
  41 is only the generator default, not proof of availability.
- **`xio3130-upstream: not a valid device model name`** → it's
  `x3130-upstream` (upstream port) + `xio3130-downstream`. Typo tax.
- **VM starts but GPU count < expected** → possible ownership, binding, enumeration or initialization issue. The registered guard checks exclusive ownership,
  live QEMU claims and existing vfio-pci binding; see docs/35-vm-guard.md.
  Do not manually detach or reset an in-use GPU.
- **Hook refuses a VM claiming GPUs it doesn't have in its config**
  → check for a stale/ghost `hostpci*` block: the generated file under
  /etc/pve may disagree with the API view after concurrent GUI/API edits
  (`qm config` vs `grep -n hostpci /etc/pve/qemu-server/<vmid>.conf`).
  Resolve the discrepancy while the VM is stopped using the supported qm
  configuration interface, then compare `qm config <vmid> --current 1` and
  `qm config <vmid>`. Do not edit a live VM configuration to bypass the guard.
- **Raw peer test fails** (`wrong>0`, HIP error, or missing `PEER3: PASS`) → possible mapping, transfer or data-integrity error. Stop and compare actual host and
  guest mapping. Check the failing mode, pair and trial in the log; do not
  accept partial results or start RCCL. See [42-raw-p2p.md](42-raw-p2p.md).
  The hardened firmware rejects detectable topology errors.
- **Host rebooted and GPUs now show `VENDOR_ID=ffff`** → possible power/link, enumeration or device failure. Stop and investigate
  offline; a controlled cold power cycle may be required. Do not assume a
  specific hardware or software cause.

- **Host BAR0 unassigned or firmware failed to enumerate a dedicated GPU chain**
  → review [37-bar-recovery.md](37-bar-recovery.md). Do not use a global PCI
  rescan or remove a root port without reviewing its entire subtree. A failed
  recovery marker requires offline investigation; do not bypass it.

- **Firmware logs P2P REFUSE or P2P DISABLED** → stop the VM. Review the
  exact profile, PCI topology, BAR sizes, aperture and ROM path. Never
  bypass refusal or benchmark a disabled ROM.
- **Bundle verification refusal** → compare current host sysfs, ownership,
  reviewed VM config and ROM hash with the generated bundle. Regenerate,
  rebuild, seal with the independently reviewed build SHA-256 and verify
  offline as required. Preserve incomplete bundle/seal markers and any
  ACS journal, including when post-ACS verification refuses. Do not edit
  hashes, delete markers or bypass the hook. See [32-generator.md](32-generator.md).
- **RCCL numerical failure, missing final receipt or timeout** → stop the
  validation. Review rank/trial diagnostics, raw HIP results and the current
  mapping. A pre-collective HIP identity or resident runtime refusal
  requires review of the actual ROCm/PyTorch packaging, manifest and
  rank mapping. Do not load a second HIP runtime or reuse a v2 receipt
  to bypass the new v3 gate. Do not use reported bandwidth or start serving. The CPU control
  group aggregates all ranks' numerical results; a nonzero worker/launcher
  exit is a failure. See [44-rccl-validation.md](44-rccl-validation.md).
- **Guest identity verification refusal** → stop qualification. Compare
  the trusted host manifest digest, firmware readback, guest PCI config
  and sysfs ranges, and KFD/DRM inventory. Missing or truncated kernel
  diagnostics are not qualified. Retain evidence and investigate offline;
  do not probe BAR sizes, write PCI registers, or clear logs to pass.
  See [41-guest-identity.md](41-guest-identity.md).
