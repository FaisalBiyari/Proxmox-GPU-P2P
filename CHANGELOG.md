# Changelog

## Unreleased — hardened source candidate

This is publicly visible experimental source, not an approved release or a
hardware-qualified deployment. The repository remains subject to
[RELEASE.md](RELEASE.md).

### Safety and deployment

- Explicit, complete GPU ownership sets and managed VM pre-start checks;
  verify current/pending and live claims, dedicated physical chains,
  VFIO binding, reset interfaces and sealed deployment bundles.
- Opt-in, scoped ACS bridge policy with readback, boot-local original
  values and restoration. Relaxing ACS deliberately weakens DMA isolation.
- Opt-in, exact-inventory BAR recovery with one-attempt parent-bus rescan,
  failure interlocks and boot/config-bound readiness.
- Inert defaults; the historical lab configuration is not an authorization.
- Transactional maintenance-only host installer, configuration preservation,
  hashed snapshots, interrupted transaction recovery and explicit rollback.
- Optional ordered systemd services; no automatic PCI recovery dependency.

### Firmware and validation

- Pinned SeaBIOS patch with generated profiles, checked topology, BAR
  sizes, windows, aperture and readback. Inert default and fail-closed
  mismatch handling.
- Per-VM generator checks live resource ranges and reviewed guest bounds,
  creates matching firmware and guest manifest artifacts, and verifies
  the sealed bundle and maintenance-only effective QEMU command.
- Version-2 guest manifest, current-boot PCI and bridge identity verification,
  KFD/DRM association and readable kernel diagnostic checks.
- Raw HIP validation of every directed pair and three modes, with full
  owner-local numerical readback and separate timing.
- RCCL numerical all-rank FP32 SUM validation and conservative separate
  transport evidence audit.
- Authenticated loopback-only vLLM TP4 example with reviewed local models,
  foreground supervision and independent API readiness check.

### Build, licensing and CI

- Original tooling remains MIT; firmware modifications retain LGPLv3
  terms and upstream attribution. Include GPL/LGPL texts and third-party
  notices; external distribution review remains required.
- CI-only ROMs built twice per variant from clean exports, matching
  same-toolchain hashes and normalized configs, corresponding-source
  archives, strict evidence manifest and private artifact controls.
- Unified qualification workflow on every push/pull request, with full
  privilege-partitioned Python coverage, native HIP compile, CPU Gloo
  tests, firmware smoke boots, and required aggregate result.
- Compatibility matrix, physical qualification runbook and private report
  template. Historical results are not evidence of current qualification.

### Extended offline auditing and public exposure

- Additional host-side input, ownership, ACS and recovery interlocks;
  checked SeaBIOS arithmetic, region containment and empty-window readback;
  installer transaction and rollback fault coverage (Stage 1, batches 1–3).
- Boot/manifest-bound collective transport receipts, guest identity and HIP
  cleanup checks, identity-bound local vLLM readiness and model/venv
  trust checks, and additional host lifecycle interlocks (batch 4).
- Raw HIP exact PCI inventory, ordinal drift detection and independently
  audited manifest/binary/log-bound v2 evidence (batch 5 part A).
- Durable private bundle creation and ROM sealing with independently
  reviewed build hash, bounded privileged companion/configuration reads,
  shared configuration digest and post-ACS bundle verification
  (batch 5 part B).
- Trusted installer source snapshots, fixed privileged subprocess
  environments, manifest-bound pre-collective HIP PCI identity and
  RCCL v3 rank-specific transport evidence, validated guest compiler
  loading and private report durability (batch 5 part C).
- Independent pinned Git-blob/source reconstruction and complete notice
  verification, bounded exact firmware package reads and strict archive
  validation, exact recovery markers and readiness publication checks
  (batch 5 part D).
  See [static audit](docs/phase2-static-audit.md).
- Public-source status and confidential security reporting guidance;
  a read-only, digest-verified historical evidence archive helper and
  synthetic regression tests. Administrative withdrawal of unapproved
  assets and full-history review are still outstanding. See
  [Stage 0](docs/50-public-exposure.md).

### Migration and outstanding gates

Existing deployments require a reviewed migration of all companion
tools/configuration and regeneration of per-VM bundles and profiles.
New ROM seals require the independently recorded build SHA-256; preserve
old complete seals only after reviewing matching build evidence. Raw HIP
qualification requires the manifest-bound runner; RCCL workers now
require the reviewed manifest/digest and v3 receipts. Privileged installer
and guest verifier invocation requires a reviewed root-controlled source
tree. The local vLLM readiness
probe requires the trusted launch identity. Do not deploy legacy
address-only verification or reuse unreviewed ROMs.
See [docs/33-installation.md](docs/33-installation.md),
[docs/32-generator.md](docs/32-generator.md) and
[docs/49-hardware-qualification.md](docs/49-hardware-qualification.md).

No physical configuration has completed the current hardware protocol.
Historical assets and retained artifacts need private archival/cleanup,
history and licensing review before any new release or distribution
approval. CI and public visibility are not release authorization. No new release tag is created by this changelog.

## v1.0.0 — historical release (unapproved legacy binary)

Earlier reference-lab implementation and benchmark observations. The
historical ROM and source-to-binary relationship have not been qualified
against the current release gates. See [RELEASE.md](RELEASE.md) for the
preserved tag/asset evidence and distribution hold. The tag remains
unchanged; do not distribute or deploy its binary as a universal ROM.
