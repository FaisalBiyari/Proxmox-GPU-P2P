# Release integrity and build provenance

**Public experimental source; distribution and deployment approval withheld.**
The repository remains public by maintainer decision. This does not resolve
historical exposure, licensing, provenance or hardware qualification gates.
CI images are not deployable releases. Do not use the historical v1.0.0 ROM.
See [public exposure remediation](docs/50-public-exposure.md) for the
administrator procedure and current outstanding actions.

## Historical release evidence (observed 2026-12-07)

The historical v1.0.0 tag is a lightweight tag at
3773a0821fd4848bdde92ac75f275e2a5351b75f.
Release ID 460922916, published 2026-11-27, includes:

| Asset | ID | Bytes | SHA-256 reported by GitHub |
| --- | --- | ---: | --- |
| seabios-p2p-v1.0.0.bin | 801513247 | 262144 | b34eef2d411a0557bde5312f2d4e7dad16a54b036c06ccfd3ea6b0d4bd6ad9d5 |
| SHA256SUMS | 801513216 | 89 | bdc9d8d6e0c20e2c183fa5e1eff4cdf958a6c1a1078bf5a17880bd0a360ab45d |

The tag's successful CI run 46046616488 (job 140667361897, artifact
15222722211) logged ROM SHA-256
acbf27d530c0b2beed2f3aaa4576c529e71d843f975c5c7630757ebb42423440
and version b52ca86-dirty-20261127_180427-runnervm3lb7s.
This differs from the uploaded ROM digest. The original binary was not
independently downloaded and hashed during this review. The pinned upstream
buildversion.py includes time and hostname for dirty builds, and the
toolchain may differ. The discrepancy is not proof of tampering; it is a
failure to establish exact source-to-released-binary correspondence.
The historical ROM is host-specific and not qualified by current CI.

## Mandatory historical cleanup on the public repository

Use a trusted administrator session with GitHub release/artifact management
permissions. The repository automation does not delete old releases, tags
or artifacts. Keep the original tag immutable; do not move it to a new
commit or replace assets under the original checksum.

1. Privately archive the old release metadata, both assets, the tag's
   source and logs, and any retained CI evidence. Independently hash the
   downloaded files against the recorded digests; keep backups outside the
   repository. If a checksum or download fails, stop and investigate.
2. Withdraw the historical binary release from public distribution: remove
   its attached assets or delete the release (not the tag) after backup.
   Record that the historical revision is unqualified. A prerelease label
   is not a publication restriction; do not rely on a draft alone.
3. Inspect all retained workflow runs and artifacts, including old ROMs
   built before matching-source packaging. Archive privately and remove
   any artifact not cleared for public access, even if current workflows
   upload only in private runs. Review old logs for identifiers, sensitive
   inputs and misleading deployment instructions. Old workflows at old
   refs may still differ from current main.
4. Review every branch/tag and the history for secrets, private topology,
   machine-specific generated profiles and binary blobs. Review the
   original tag's source and license separately. If historical material
   must remain private, consider publishing a separately reviewed
   source-only repository or coordinate targeted history remediation with
   the maintainer. Previously public copies may remain accessible.
5. Re-fetch GitHub release/assets, refs, and paginated Actions artifact
   inventories after remediation. Require independent confirmation of the
   cleanup. Record any outstanding items as unresolved public exposure;
   do not approve distribution or deployment while they remain unresolved.

The 2026-12-13 review observed the historical release with both attached
assets and 21 unexpired Actions artifacts (13 scheduled to expire on
2026-12-14 UTC, eight in February–March 2027). This was a metadata review,
not independent archive verification or proof of withdrawal. Inventory is
dynamic; do not use a fixed count as a gate.

## Current CI evidence

The CI-only build helper exports the pinned SeaBIOS commit into fresh
directories rather than building a dirty Git worktree. It applies the
exact project patch, uses the same reviewed configuration for both
variants, and emits a fixed .version plus EXTRAVERSION containing the full
project commit and variant. It rejects the upstream time/hostname fallback.
Both variants are independently built twice in separate directories using
the same toolchain and explicit environment. Their respective ROM hashes
must match, and their normalized configs must be identical across all four
builds. No live host configuration or host-generated profile is involved.

The runner is Ubuntu 24.04; package versions and runner image metadata
are recorded, not immutably pinned. Actions dependencies in the ROM
workflow are pinned to commit IDs. Identical same-run builds are evidence
of reproducibility in that specific toolchain environment, not a guarantee
across independent runners, compilers, dates or operating systems.

The source archives reconstruct the actual clean export, retain exact
configuration/header, notices, build metadata, and applicable project
files. The evidence verifier captures bounded regular single-link files
and hashes/parses the same bytes, validates exact 256 KiB ROM size and
strict digest/size types, checks complete rebuild receipts and expected
smoke-log markers. Archive inspection bounds compressed and all expanded
tar bytes, rejects traversal, special/sparse members, links, duplicates,
file/directory conflicts, truncated or trailing gzip/tar data without
extracting. Before publication, independently compare each pinned
upstream Git blob, apply the reviewed patch to a fresh export, regenerate
the synthetic header, and compare every source member with that
reconstruction. Project inputs must match the actual reviewed commit;
recompute the complete notice inventory rather than trusting archive
hashes or reported notice lines. Recheck package bytes and inventory
around receipt publication. These checks do not authenticate a
malicious initial verifier or other same-user/privileged writers.
PROVENANCE.json records the run ID, attempt, project/upstream revision,
file sizes and SHA-256, and explicitly disclaims deployment qualification
and public distribution authorization. SHA256SUMS covers every other
package member, including the manifest.

## Independent verification

Retrieve a retained private-review artifact only from the independently
identified successful GitHub Actions run. Current public runs deliberately
do not upload test ROM packages; for independent evidence use a controlled
local rebuild or isolated private review environment, not a public upload. Check its ZIP digest against the GitHub artifact API,
not a checksum supplied by the archive itself. Inspect the ZIP member
names before extracting into a fresh unprivileged directory; reject
absolute/traversing paths, links, duplicates and unexpected contents.
Check out the exact project commit separately from the downloaded
archive. Obtain a separately reviewed SeaBIOS checkout at the pinned
commit. Never run scripts from the downloaded package. From the trusted
project checkout:

```sh
python3 scripts/verify-rom-evidence.py verify /path/to/extracted-package \
  --project-commit <full-reviewed-commit> --run-id <run-id> --run-attempt <attempt> \
  --upstream-tree /path/to/independently-reviewed-seabios
(cd /path/to/extracted-package && sha256sum -c SHA256SUMS)
```

The upstream checkout must have HEAD at
b52ca86e094d19b58e2304417787e96b940e39c6; its committed objects, not
mutable working tree source, supply the independent reconstruction.
Package files must be regular, single-linked and not group/world
writable. Keep all verification files in a private unprivileged workspace.

The verifier deliberately compares archived project files with the trusted
checkout and validates the receipt against independently supplied run
identity. Verify the run's workflow, conclusion, actor, ref and commit
through GitHub. The manifest and checksums are not digital signatures or
independent build attestations. The source hashes and build receipts are still self-reported by CI,
but the verifier now independently reconstructs and checks the entire
patched source against pinned Git objects and reviewed project inputs.
The normalized config, generated build metadata and binary-to-source
relationship still require an independent build in a separate
environment before any external binary release. Do not run arbitrary archive scripts
or use these test ROMs on real hardware.

## Release gate

Prefer a new, source-only release of the reviewed commit. Require:
- Historical cleanup and history review, as above.
- All required CI jobs passing at the exact candidate revision.
- Resolved licensing/third-party notice review (LICENSING.md).
- Recorded hardware qualification at the exact reviewed candidate revision,
  following [docs/49-hardware-qualification.md](docs/49-hardware-qualification.md),
  a reviewed private [report](docs/qualification-report-template.md), and
  explicit supported configurations in [COMPATIBILITY.md](COMPATIBILITY.md).
  No configuration is currently marked qualified. Do not publish historical
  results as evidence of current hardware qualification. Optional paths not
  tested remain unqualified and disabled.
- Reviewed README, safety warnings, limitations and [changelog](CHANGELOG.md).
- A new version tag fixed to the approved commit, never reused or moved.
- A signed tag or independently verified release signature/attestation,
  with trust and verification instructions if binaries will be published.
- For each external ROM, exact corresponding source and build inputs,
  independently verified binary/source digests and hardware-specific
  qualification; no generic host-derived ROM or synthetic test ROM.

No workflow automatically publishes a release or changes visibility.
A passing CI manifest is not release approval. The existing public source
visibility does not waive review of source and historical material or
authorize a new release. Do not
claim cross-toolchain reproducibility or physical routing from CI.
