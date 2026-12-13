# Proxmox-GPU-P2P

**Switch-local GPU peer-to-peer inside Proxmox VMs.**

> **Experimental public source — not approved for production deployment.**
> The current hardened revision has passed automated CI, but no physical GPU
> configuration is currently qualified. The historical v1.0.0 ROM predates the
> hardening, has unresolved source-to-binary correspondence and must not be
> downloaded for deployment, flashed, or reused. Public visibility is not
> release clearance. See [RELEASE.md](RELEASE.md) and [COMPATIBILITY.md](COMPATIBILITY.md).
> Report security concerns privately using [SECURITY.md](SECURITY.md).

The reference lab reported promising results. Historical benchmark numbers
below are not results of the new harnesses.

On the reference platform, redirected peer traffic and host-staged copies
limited observed throughput. The project is designed to enable local
peer routing within an appropriate physical PCIe switch by using
host-physical BAR identity, a patched guest SeaBIOS ROM, reviewed ACS policy,
and a QEMU virtual switch. It does not patch the host kernel. This is not a
universal VFIO limitation or a guarantee of physical routing.

## Historical reference results (not current qualification)

| Result (reference lab, 4× AMD V620 on a PLX switch) | |
|---|---|
| Raw P2P, all 12 directions | **10.1–11.6 GiB/s** (was 4.9) |
| Historical destination-checked SM stores | **0 mismatches / 4 M words per pair** (legacy harness; not full numerical qualification) |
| Historical RCCL allreduce busbw (TP4) | **11.44 GiB/s** (reported `via P2P/IPC`, was 1.31 SHM; legacy harness) |
| vLLM 27B fp16 TP4 decode | **47.2 t/s @1K · 41.6 t/s @240K** |
| Reference bare-metal | 12.23 GiB/s → historical in-VM result ≈ 93.5 % |

> The historical normalized bus bandwidth and transport logs are consistent
> with switch-local traffic, but busbw is not a physical link measurement.
> Confirm route, identity, ACS and numerical correctness on the actual hardware.

## How (one paragraph)

SeaBIOS is patched to place the GPUs' device-memory BARs at their
**host-physical addresses** (identity), so guest peer pointers survive VT-d
translation as addresses the *switch* can route locally. Parent bridge
windows are forced to match, and the kernel inherits the layout instead of
relocating it. Doorbell BARs need no identity (CPU MMIO is IOMMU-remapped),
which frees the window algebra for 4-GPU support. Finally the GPUs are
presented under a QEMU `x3130` **virtual switch** — without sibling topology,
RCCL computes `isAllDirectP2p=0` and silently falls back to host-staged SHM
at 1/9 the bandwidth. Nothing about this needs a custom kernel.

## ⚠️ Before you touch anything

Read **[docs/90-safety.md](docs/90-safety.md)**. This project manipulates
config space and firmware placement. Done wrong (raw `setpci` on a *live*
GPU, secondary bus resets, inconsistent BAR/window maps) it can wedge GPU
firmware until a **cold power-cycle** — and on some boards wedge the boot.
The scripts here are deliberately constrained; don't freelance.
**Trusted environments only:** switch-local DMA can bypass IOMMU isolation.
Read [docs/36-acs-policy.md](docs/36-acs-policy.md) before enabling ACS.

## Quickstart

This is a maintenance procedure for a dedicated, trusted test host, not an
unattended quick deployment. Review the hardware protocol before changes.
Start with the inert [configuration template](etc/gpu-p2p.conf) and
[configuration/migration guide](docs/34-configuration.md). All hardware
changes require explicit host-specific authorization. The historical lab
inventory is separate in `examples/reference-lab.conf`; never install it
unchanged or copy its addresses onto another host.

0. **Install host components**: follow [docs/33-installation.md](docs/33-installation.md)
   for the transactional installer, service activation, migration and rollback.
   Installation does not activate hardware changes.
1. **Preflight** (host): GPUs' BAR0 and doorbell BARs assigned; IOMMU on;
   `dmesg` healthy — `docs/30-vm-config.md`. If firmware leaves BARs
   unassigned, use the explicitly opt-in [BAR recovery procedure](docs/37-bar-recovery.md)
   before generating the map or applying ACS.
2. **Generate your map** (host):
   Follow [docs/32-generator.md](docs/32-generator.md) to generate a reviewed
   per-VM deployment bundle, with actual host and guest constraints.
   *Never hand-copy addresses.*
3. **Build the ROM**: [docs/20-build-rom.md](docs/20-build-rom.md), using
   the generated profile header. The default build is inert; CI images and
   historical release assets are not generic deployment ROMs.
4. **Configure ACS**: follow [docs/36-acs-policy.md](docs/36-acs-policy.md)
   for explicit bridge approval, dry-run, apply and restoration. Enable the
   boot unit only after qualification; order it after PCI rescans.
5. **Configure the VM**: args from step 2, both guard components installed and
   registered per [docs/35-vm-guard.md](docs/35-vm-guard.md); install the
   reviewed set-specific ROM, seal its digest, verify the deployment bundle
   and effective VM configuration, and pre-bind GPUs with workloads stopped
6. **Boot & verify** (guest): follow [docs/41-guest-identity.md](docs/41-guest-identity.md).
   Require the reviewed version-2 manifest, independently recorded host digest,
   current-boot report and `VERIFY-IDENTITY: PASS` before raw P2P tests.
7. **Validate raw P2P**: follow [docs/42-raw-p2p.md](docs/42-raw-p2p.md);
   require the manifest-bound runner, exit 0, `PEER3 EVIDENCE PASS` and
   complete `PEER3: PASS` for all directed pairs and three transfer modes.
   Preserve the v2 receipt and compare bandwidth against actual hardware baselines.
8. **Validate RCCL**: follow [docs/44-rccl-validation.md](docs/44-rccl-validation.md)
   for the manifest-bound all-rank FP32 SUM test (pre-collective HIP PCI
   identity) and separate per-rank channel evidence audit. Require a v3
   numerical receipt and both gates before application testing.
9. **Serve the model**: follow [docs/46-vllm-serving.md](docs/46-vllm-serving.md)
   for the authenticated loopback-only TP4 launcher, private key, readiness
   check and supervised operation. Review serving transport independently;
   remote access requires a separately reviewed authenticated gateway.

## Automated qualification

The [qualification workflow](.github/workflows/qualification.yml) runs on
all pushes and pull requests. It requires every test job to pass, including
both privilege partitions with zero skips, native HIP compilation, CPU Gloo
fault tests and firmware rebuild/provenance checks. See
[docs/48-ci.md](docs/48-ci.md) for the exact check and its limitations.
A successful workflow is not physical hardware or publication clearance.

## Hardware qualification

See [COMPATIBILITY.md](COMPATIBILITY.md) for the precise evidence levels,
qualified scope and unsupported configurations. The Mac Pro 2019 / V620
reference lab remains the first candidate, not a certification of this
revision. No hardware configuration is currently marked qualified.
Follow [docs/49-hardware-qualification.md](docs/49-hardware-qualification.md)
and complete the [private report template](docs/qualification-report-template.md)
with actual observations before promoting any configuration. Keep raw host
profiles and reports out of the public repository.

## Layout

- `patches/seabios/` — the identity patch (LGPL-3.0-only) + the exact build config
- `scripts/` — generator (MIT — the real product), ACS clear, verify, peer3.cu, rccl-check
- `systemd/` + `hooks/` — optional ordered boot services and managed-VM interlocks
- `scripts/install-host.py` — maintenance-only file installation and rollback
- `examples/` — authenticated local TP4 vLLM launcher and API readiness probe
- `docs/` — theory, build, config, validation, troubleshooting, safety

## License

Original tooling/docs: MIT. SeaBIOS-derived firmware patch and generated
firmware header code: LGPL-3.0-only. Upstream SeaBIOS files retain their
individual license notices. See [LICENSING.md](LICENSING.md),
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [LICENSES/](LICENSES/).

Do not distribute a ROM without its exact corresponding source and applicable
notices. CI ROM packages are for private review only; the historical v1.0.0
release is not cleared for public distribution. See [RELEASE.md](RELEASE.md)
for the distribution hold, historical asset cleanup, independent provenance
verification and release gates. Physical qualification remains mandatory. No warranty — see safety doc.
