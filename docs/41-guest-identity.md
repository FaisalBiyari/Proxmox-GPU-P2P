# 41 · Guest PCI identity qualification

The guest verifier is read-only with respect to PCI, drivers, firmware
and KFD. Run it as root inside the reviewed SeaBIOS Linux guest after
host bundle verification, fresh firmware PASS/readback review and GPU
driver initialization, before any P2P or collective workload. Do not
change PCI config or use BAR sizing probes to repair a refusal.

## Prepare the reviewed manifest

Correction 9 changes guest-expected.json to schema version 2. It includes
the VMID, aligned aperture, upstream slot (if explicitly selected), each
host/guest BDF pair, vendor/device/class/subsystem IDs, BAR0 and doorbell
sizes/addresses, and downstream windows. Regenerate and review the
deployment bundle with the updated generator, with the VM stopped.
Older address-only arguments and v1 manifests are intentionally refused.
An existing bundle will not pass the new host guard until migrated.
Retain previous working bundles/ROMs/configuration for rollback. If the
profile/header and ROM are unchanged, review the retained build evidence
and seal the reviewed image in the new bundle; otherwise rebuild.

On the trusted host, verify the bundle as described in
[32-generator.md](32-generator.md), then record the expected SHA-256:

```sh
sha256sum /etc/proxmox-gpu-p2p/<VMID>/guest-expected.json
```

Transfer that exact file into the intended guest by a trusted means.
Keep the host-recorded digest independently; do not calculate the expected
digest from the unverified guest copy. The generated verify-identity.args
contains the manifest filename and digest for reference; it is not shell
code. A digest detects mismatched content but does not sign the manifest
or attest to a malicious guest. Use a trusted administrator.

From a reviewed root-controlled copy of the updated repository in the
guest (real root-owned directories and source files, no writable or
symlinked ancestors), create a new private root-owned evidence directory
(mode 0700) and run:

```sh
sudo bash scripts/verify-identity.sh \
  --manifest /path/to/guest-expected.json \
  --sha256 <host-recorded-lowercase-SHA256> \
  --report /root/private-evidence/new-guest-identity.json
```

The Python entrypoint needs its adjacent compile-rom-profile.py companion.
It compiles the exact bounded, validated source descriptor, not cached
bytecode. For unprivileged benchmark manifest parsing, the reviewed
source tree may be owned by that user or root, without writable
ancestors (a root-owned sticky ancestor such as /tmp is allowed for an
unprivileged user). Root verification requires root-controlled ancestry.
The optional report is created exclusively (0600), with file and
directory synchronization; a failed publication is not a PASS.
The manifest digest and boot are rechecked before publication.
Retain the report and digest with the matching host bundle, fresh
per-VM firmware log, and subsequent numerical qualification evidence.

## Verification contract

- Strict manifest schema, no duplicate JSON keys, 2–8 AMD GPU functions,
  unique BDF mappings, valid exact integer profile ranges, independently
  supplied digest and firmware aperture limit.
- Legacy BIOS boot (UEFI refused), Q35 host bridge, exactly one TI 8232
  upstream switch on the root bus, TI 8233 downstream ports in the
  generated slots, exact expected descendants, no extra GPU functions.
  Unrelated emulated VGA devices outside the switch are permitted;
  unexpected AMD GPUs, known other GPU-vendor devices and accelerators
  are refused. This is not a general-purpose PCI device classifier.
- Expected PCI vendor/device/class/subsystem values in sysfs and config
  space, amdgpu binding, memory decoding and GPU bus mastering enabled.
- Exact BAR0 and doorbell start, inclusive end, size/type and enabled
  resource flags in Linux sysfs. Also check the actual 64-bit PCI BAR
  registers, unused upper-half resource entries and absence of additional
  prefetch resources. No BAR probes or register writes.
- Bridge PCIe port type, primary/secondary/subordinate bus numbers,
  64-bit prefetch window registers and matching kernel resource windows.
  The upstream range starts at the profile hole start and ends at the
  last downstream window; it need not cover the entire high aperture.
  Bridge resource indexes are discovered rather than hardcoded.
- KFD GPU topology has exactly the expected PCI inventory, unique gpu_id
  and render minor per GPU, canonical unsigned node IDs (no aliases),
  correct IDs, and matching DRM render-device sysfs links. Partitioned/multiple KFD nodes on one physical PCI function
  are outside this contract. KFD enumeration is not a HIP peer-access test.
- The fixed /usr/bin/dmesg command uses a restricted PATH/locale and
  closed stdin. It must succeed, without stderr, with a readable snapshot containing
  the Linux version boot-start marker and no recognized message-loss
  markers or GPU/doorbell/PSP/ring/IOMMU/PCIe error signatures. A missing
  boot marker or inaccessible log is NOT QUALIFIED. Increase kernel log
  retention through a reviewed guest boot configuration if necessary;
  do not clear or suppress the logs to pass. A matching signature needs
  investigation even if unrelated to P2P.
- A second PCI/KFD snapshot, final diagnostic read, nonzero boot-ID and
  repeated legacy-BIOS checks reject observable changes and late kernel
  errors during verification. This is not an atomic hardware snapshot or
  a lifetime guarantee; prevent concurrent device changes.

Require exit 0 and VERIFY-IDENTITY: PASS. The JSON evidence records the
boot ID, expected/observed mapping, bridge windows, KFD/DRM associations
and kernel-log hash. The verifier cannot prove that host devices of the
same model have not been swapped, that firmware log provenance is
authentic, that every kernel error was retained, or that real DMA is
switch-local. The regex-based diagnostic check is not proof of absence
of all faults. Review full kernel logs as well.

Re-run after every boot and before qualification or after any PCI/driver
change. Compare HIP peer3 PCI BDFs and RCCL communicator PCI IDs with
this manifest/report; neither benchmark's ordinal order alone is
sufficient. RCCL now requires the reviewed manifest and independent
digest before GPU selection and collective creation; the v3 receipt binds
each rank to the pre-collective HIP PCI mapping. The transport audit
requires the same manifest digest, original directory and guest boot,
and checks each communicator's rank PCI identity against that mapping. Re-run the guest verification
after workloads for the final hardware report. A successful identity
check does not replace raw peer tests,
collective numerical tests, transport evidence or hardware qualification.
Do not continue if any gate fails.

## Tests

```sh
python3 -m unittest discover -s tests -p test_guest_identity.py -v
```

Fixtures simulate PCI config registers, sysfs resources, topology,
KFD/DRM and kernel logs. No actual hardware is accessed in these tests.
