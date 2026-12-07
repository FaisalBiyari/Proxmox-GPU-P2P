# Release integrity and build provenance

**Publication hold: keep this repository private until the checklist below
is satisfied.** CI images are not deployable releases.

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

## Mandatory historical cleanup before public visibility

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
   source-only repository rather than making all old history public.
5. Re-fetch GitHub release/assets, refs, and paginated Actions artifact
   inventories immediately before changing visibility. Require independent
   confirmation of the cleanup. Keep the repository private if any
   outstanding item cannot be verified.

The audit found the historical release and 12 unexpired artifacts at one
point in time. Inventory is dynamic; do not use a fixed count as a gate.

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
files. The evidence verifier checks a fixed package inventory, hashes,
matching source content, version/variant metadata, two rebuild receipts
and expected smoke-log markers. Archive inspection rejects traversal,
links, duplicate members and oversized contents without extracting.
PROVENANCE.json records the run ID, attempt, project/upstream revision,
file sizes and SHA-256, and explicitly disclaims deployment qualification
and public distribution authorization. SHA256SUMS covers every other
package member, including the manifest.

## Independent verification

Retrieve the artifact only from the independently identified successful
GitHub Actions run. Check its ZIP digest against the GitHub artifact API,
not a checksum supplied by the archive itself. Inspect the ZIP member
names before extracting into a fresh unprivileged directory; reject
absolute/traversing paths, links, duplicates and unexpected contents.
Check out the exact project commit separately from the downloaded
archive. From that trusted checkout:

```sh
python3 scripts/verify-rom-evidence.py verify /path/to/extracted-package \
  --project-commit <full-reviewed-commit> --run-id <run-id> --run-attempt <attempt>
(cd /path/to/extracted-package && sha256sum -c SHA256SUMS)
```

The verifier deliberately compares archived project files with the trusted
checkout and validates the receipt against independently supplied run
identity. Verify the run's workflow, conclusion, actor, ref and commit
through GitHub. The manifest and checksums are not digital signatures or
independent build attestations. The source hashes in the inventory are
self-reported by CI; independently reconstruct the tree from the pinned
upstream commit and reviewed patch and rebuild in a separate environment
before any external binary release. Do not run arbitrary archive scripts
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
A passing CI manifest is not release approval. A source-only distribution
still requires review of the source and historical material. Do not
claim cross-toolchain reproducibility or physical routing from CI.
