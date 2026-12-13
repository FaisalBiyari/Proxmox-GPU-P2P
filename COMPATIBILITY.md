# Hardware compatibility and qualification status

**No physical configuration has yet been qualified against the complete
hardened release candidate.** Automated CI is not a hardware certification.
Do not install on production systems or assume that a matching GPU ID is
sufficient. The project intentionally relaxes PCIe isolation; it is for a
single trusted administrative domain, not mutually untrusted tenants.

## Evidence levels

| Level | Meaning |
| --- | --- |
| Historical observation | Earlier lab experiment, not reproduced by the current tools |
| Automated | Synthetic tests, native compilation, CPU Gloo or QEMU smoke boot; no physical GPU run |
| Candidate | Accepted by the documented design constraints, but not yet physically qualified |
| Qualified | Exact revision, host/guest stack, device set and operating mode have passed the hardware protocol with reviewed evidence |
| Outside scope | Not supported by the current deployment contract |

## Current matrix

| Platform or feature | Evidence/status |
| --- | --- |
| Mac Pro 2019, 4 AMD Radeon PRO V620 functions (1002:73a1), PLX PEX8780/96 physical chain, PVE 9 / 6.17.13-21-pve | Historical observation only; first candidate for current qualification |
| Two separate four-GPU sets on disjoint physical switch chains | Historical reference inventory and automated ownership-policy tests; simultaneous current workloads not qualified |
| 2–8 AMD GPU functions per set, one function per physical slot | Solver and validation contract; each count, GPU model and topology needs physical evidence |
| gfx1030 HIP kernels | Native compile/link in hosted CI, not GPU execution |
| Linux/amdgpu guest with matching ROCm, HIP and RCCL | Candidate; exact versions, firmware, a single identifiable resident HIP runtime and supported RCCL log formats must be recorded; v3 evidence required |
| Q35 + patched pinned SeaBIOS + generated x3130/xio3130 topology | Candidate; CI proves inert boot and expected refusal on missing topology, not a successful real-device identity boot |
| Stock PVE/Linux host kernel | Intended design; no project host-kernel patch; exact host and guest driver/kernel combinations need testing |
| Optional scoped BAR recovery | Automated synthetic inventory/recovery tests; only qualify on a naturally observed missing-BAR condition |
| Authenticated vLLM TP4 serving | Offline launch-policy tests; physical runtime and model qualification outstanding |
| Native hostpci managed deployment, PCI hotplug, migration/HA, extra switch functions, mediated/SR-IOV GPU partitions | Outside current deployment contract |
| UEFI/OVMF, NVIDIA GPU runtime, non-AMD doorbell layouts, XGMI-specific configurations | Outside current qualification scope; require separate implementation/review |
| Mutually untrusted VMs/devices or workloads | Outside scope, irrespective of IOMMU groups |

Physical acceptance requires exact PCI identity, resource ranges and bridge
windows, expected firmware readback, amdgpu/KFD enumeration, all directed
raw transfers and collective numerical correctness, reviewed transport and
route evidence, actual application results, and safe lifecycle/restoration
behavior. A passing subset does not promote untested configurations.

## Historical results

Earlier reference-lab observations on four V620 GPUs were reported as
10.1–11.6 GiB/s raw peer bandwidth (redirected baseline approximately
4.9 GiB/s), 11.44 GiB/s normalized RCCL all-reduce busbw (SHM baseline
1.31 GiB/s), and bare-metal busbw 12.23 GiB/s. The latter ratio is about
93.5%. Earlier vLLM 27B FP16 TP4 decode observations were 47.2 tok/s at
1K and 41.6 tok/s at 240K. These are not results of the hardened test
harnesses. The legacy raw numerical check covered only a subset of the
new correctness contract; normalized collective busbw is not a physical
link measurement. No universal performance threshold or hardware
compatibility claim follows from these observations.

## How to add a qualified configuration

Follow [docs/49-hardware-qualification.md](docs/49-hardware-qualification.md)
and complete the [private report template](docs/qualification-report-template.md).
Record the exact candidate commit and successful CI run, versions, set
size, host/guest topology, tested scenarios, limitations and failure evidence.
A reviewer must confirm the evidence before this matrix is promoted.
Any firmware/profile/PCI map, relevant runtime, configuration or kernel
change requires a scope review and appropriate requalification. Hardware
qualification does not waive the licensing or release-integrity gates in
[RELEASE.md](RELEASE.md). Do not publish raw host evidence or generated
profiles; publish only an explicitly approved sanitized summary.
