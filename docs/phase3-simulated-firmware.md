# Stage 2 — Successful simulated firmware qualification

Status: design and upstream inspection complete; endpoint and positive
boot harness not yet implemented or executed. Physical hardware is
unavailable. Keep test-only firmware, QEMU and all logs separate from
deployable host-specific ROMs. The public repository must not upload
test binary packages or imply hardware qualification.

## Why a new endpoint is required

Current CI builds the inert ROM and a two-GPU synthetic profile twice,
boots the inert image, and verifies that the enabled image refuses a
missing topology. The positive path has not been booted. The existing
synthetic profile is also used by AMD-oriented guest verifier fixtures;
do not repurpose or weaken those fixtures. QEMU's stock pci-testdev
exposes small BAR0/1 and optional 64-bit prefetchable BAR2, not two
large 64-bit prefetchable memory BARs at 0 and 2 as required by the
firmware profile. See the
[QEMU PCI test device documentation](https://www.qemu.org/docs/master/specs/pci-testdev.html).

Reviewed candidate for isolated simulation only:
QEMU v9.2.4, commit b2995afed254e4804611df52210067a4d5dbdf0b
(the annotated tag resolves to this commit). This is a pinned research
baseline, not an endorsed production/security update. At that revision
the [test device](https://github.com/qemu/qemu/blob/b2995afed254e4804611df52210067a4d5dbdf0b/hw/misc/pci-testdev.c)
uses unbacked MemoryRegion for large BAR2. The
[upstream](https://github.com/qemu/qemu/blob/b2995afed254e4804611df52210067a4d5dbdf0b/hw/pci-bridge/xio3130_upstream.c)
and [downstream](https://github.com/qemu/qemu/blob/b2995afed254e4804611df52210067a4d5dbdf0b/hw/pci-bridge/xio3130_downstream.c)
models provide the expected x3130-upstream and xio3130-downstream names
and TI switch identities/port capabilities.

## Proposed isolated model

Build a test-only PCIe endpoint in a pinned QEMU source tree. Preserve
upstream stock devices and production firmware unchanged. Use a distinct
test device name and a synthetic fixture with test PCI IDs and an
accepted accelerator class, not an actual AMD GPU identity. Implement
only PCI enumeration and two unbacked 64-bit prefetch memory regions
(BAR0 and BAR2, using a reviewed 32 GiB and 2 MiB initial shape).
No DMA, GPU execution, VFIO, driver emulation, network, real host
device mapping or backed 32 GiB allocation. The only purpose is
firmware allocator and config-space testing. Document licensing,
attribution and exact QEMU source/patch/toolchain before building.
No QEMU source or binary is taken from an unreviewed archive.

Create a separate simulated-only profile and deterministic Q35/TCG
command generator. Explicitly choose physical-address width, RAM bound,
64-bit hole size, upstream root slot, downstream slots 0..N-1, bus
numbers 2..N+1 and endpoint function zero. Compare the planned placement
to the firmware compiler's reviewed ranges. Never use this profile
with actual GPUs or install the simulation ROM on a host.

## Acceptance and negative matrix

| Scenario | Expected result |
| --- | --- |
| Disabled firmware | DISABLED, no fixed-placement claim |
| Enabled profile, absent topology | REFUSE, no PASS |
| Matching 2 endpoints | PASS and exact independent BAR/window readback |
| Matching 4 endpoints | PASS and exact independent BAR/window readback |
| Matching 8 endpoints | PASS and exact independent BAR/window readback |
| Additional legitimate root high resource | PASS only if correctly placed outside reserved switch windows |
| Wrong device identity, bus or slot | REFUSE, no PASS |
| Wrong 64-bit BAR type or size | REFUSE, no PASS |
| Unexpected downstream function or extra prefetch BAR | REFUSE, no PASS |
| Insufficient physical width or impossible root placement | REFUSE, no PASS |
| Tampered log, incomplete or inconsistent PCI readback | Harness refusal; no evidence receipt |

Positive acceptance requires an actual firmware execution under TCG,
one complete expected P2P PASS marker without REFUSE/DISABLED, and
independent readback of config registers (both halves of each BAR,
type flags, bridge bus numbers, prefetchable windows, empty windows and
unrelated resource placement). A QMP query alone may omit raw register
flags; use a bounded local QMP control connection to pause execution
after a valid marker and an isolated qtest config-space read helper
where supported by the reviewed QEMU build. Do not write BAR probes
after firmware completes. Validate the observed PCI config against the
profile using independent code, not a duplicate PASS string parser.
Terminate only the isolated simulator through its own process handle;
no physical GPU resets or kernel PCI writes.

## Implementation order and limits

1. Build a minimal pinned QEMU x86_64-softmmu TCG model; prove exact
   identity, unbacked BAR sizes/types and bridge topology.
2. Generate a distinct simulation profile, build from the unmodified
   production patch and run a matching two-endpoint boot. Investigate
   allocator/refusal results without removing any production safety gate.
3. Add independent readback, strict time/size bounds, expected negative
   cases, then 4/8 endpoints and unrelated root resources.
4. Integrate the bounded harness in an isolated hosted CI job with
   pinned inputs, provenance and explicit no-public-binary-upload
   policy. Require actual positive and negative tests to pass at the
   candidate commit; no skip or prebuilt success fixture.
5. Retain test-only proof of register programming, not physical
   GPU performance, amdgpu binding, ACS, VFIO, peer DMA or RCCL.

The exact QEMU build configuration, device implementation, test
PCI identity and supported QMP/qtest interfaces must be verified in
the next implementation batch. No success is claimed from this plan.
