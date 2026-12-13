# 40 · Validation ladder — each rung gates the next

For an actual hardware qualification campaign, follow the complete
[49-hardware-qualification.md](49-hardware-qualification.md) protocol and
[qualification-report-template.md](qualification-report-template.md).
The ladder below is per VM and per boot; it is not the complete host
installation, concurrent-set, service or restoration qualification.
No physical configuration is currently qualified against the hardened
revision; see [../COMPATIBILITY.md](../COMPATIBILITY.md).

1. **Firmware decisions** (host, after `qm start`)
   In a fresh per-VM firmware debug log, require `PCI: P2P PASS:` and no
   `P2P REFUSE` or `P2P DISABLED`. Compare every fixed BAR and bridge
   window to the reviewed profile. Missing or mismatched values = stop.

2. **Guest PCI identity and kernel agreement** (guest)
   Follow [41-guest-identity.md](41-guest-identity.md). Verify the version-2
   manifest against the independently recorded host digest, requiring exit 0
   and `VERIFY-IDENTITY: PASS`. Retain the report for the current boot.

3. **Compute enumeration** (guest)
   Compare the ROCm-visible GPU PCI inventory to the verified KFD/DRM
   mapping and manifest. A count alone is not a peer-access test.

4. **Raw P2P numerical validation** (guest)
   Follow [42-raw-p2p.md](42-raw-p2p.md). Build with `hipcc -std=c++17 -O2 scripts/peer3.cu -o peer3`;
   use the manifest-bound `peer3-run.py` invocation with the reviewed host
   digest and exact binary digest. Require exit 0, `PEER3 EVIDENCE PASS`,
   fresh v2 receipt, final `PEER3: PASS`, and full directed-matrix counts for
   HIP peer-copy, kernel stores and kernel loads. Every trial must report
   `wrong=0`, including source preservation and guard checks. Compare PCI
   identities with the guest bundle. Evaluate bandwidth separately against
   measured baselines; do not infer SDMA or switch-local routing from numerical PASS.

5. **RCCL collective numerical validation and transport evidence** (guest)
   Follow [44-rccl-validation.md](44-rccl-validation.md). Launch with the exact
   expected rank count via single-node torchrun, reviewed host manifest
   and independent digest, and a fresh private log directory. Require `RCCL NUMERICAL PASS`, every word on every rank in
   every trial verified, a v3 manifest-bound numerical receipt and
   launcher exit 0. Then run the separate
   manifest-bound `rccl-transport.py` audit in the same guest boot and
   original run directory (see [44-rccl-validation.md](44-rccl-validation.md))
   and require `RCCL TRANSPORT EVIDENCE PASS`. Compare reported PCI
   identities to the guest bundle, review bandwidth
   against the hardware baseline and verify actual route evidence. A log
   match or normalized busbw alone is not proof of physical routing.

6. **Application** — follow [46-vllm-serving.md](46-vllm-serving.md) for the
   authenticated loopback-only TP4 serving example, with original RCCL tuning.
   Require an actual API authentication/readiness check and a known inference
   request. Review the serving communicator transport independently; process
   launch or a single P2P log line is not qualification.

## If a rung fails
→ docs/50-troubleshooting.md (symptom table). Do not "benchmark anyway":
some fallback modes can report numerical success despite different transport
or performance. A refusal or incomplete gate is not qualification.

## Operational note
Run validation rungs 4–5 with the GPUs otherwise **idle**: a raw P2P harness
started while a serving stack holds KFD can wedge in `D` state (observed).
Stop the workload, validate, and restart only after every gate passes.
An incomplete or stuck run is a failure; recover offline, not by forcing PCI removal.
