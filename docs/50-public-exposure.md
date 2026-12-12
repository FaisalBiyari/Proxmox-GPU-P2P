# Stage 0 — Public exposure remediation

Status: open. The repository remains public by maintainer decision. Public
visibility is not a release, licensing, deployment or hardware qualification
approval. No historical release or artifact withdrawal is claimed until
independently verified. No hardware access is needed for this procedure.

## Observed baseline (2026-12-13, Riyadh)

The hardened candidate at 241ea579787a7ff730e538fea3704319c0b20c5a passed
all eight qualification jobs in run 49033724266 (304 Python tests, zero
skips). No new test-only ROM was uploaded by that public run.
The historical lightweight v1.0.0 tag remains at
3773a0821fd4848bdde92ac75f275e2a5351b75f. Release 460922916 contained
both legacy assets: 801513247 (ROM) and 801513216 (checksum).
See [RELEASE.md](../RELEASE.md) for the unresolved source/binary discrepancy.

The API reported 21 unexpired artifacts, including 13 scheduled to expire
on 2026-12-14 UTC and eight in February–March 2027. This is an observation,
not an archive receipt. Re-inventory; do not assume those numbers remain
current or that expiry erases earlier downloads. There was one main branch,
no configured rulesets returned, and no branch protection. Source tree
inventories at the historical tag and hardened HEAD were inspected, but
that is not a full-history or secret scan.

## A. Preserve evidence first (administrator; urgent)

Use a trusted, unprivileged workstation with GitHub CLI, Git, Python 3,
and a separately controlled private backup location outside any checkout,
sync/public share or CI runner. Authenticate through GitHub CLI using the
repository owner's approved credentials; never paste tokens into commands,
logs or issues. Do not use a production Proxmox host for this task.

Review the current script before running it from the trusted checkout.
The helper uses GET only, inventories all pages, prioritizes expiring
artifacts, downloads raw bytes without extracting them, verifies the
GitHub-reported size and SHA-256 and writes individual receipts. It does
not remove assets, modify releases, or establish corresponding source.

```sh
umask 077
mkdir -m 700 "$HOME/p2p-private-evidence"
python3 -I scripts/archive-historical-evidence.py \
  --destination "$HOME/p2p-private-evidence/archive-20261213"
```

Choose a new unique directory for any subsequent attempt. If the parent
already exists, verify it is owned by you and mode 0700 instead of
changing permissions blindly. The helper stops on inconsistent inventories
and historical tag/release identity changes. A failed item may leave a
private partial file and an unverified receipt. Do not delete that item
on the basis of an incomplete archive. If an artifact has already
expired, document the missing evidence; do not claim preservation. If a
release asset has already been removed, archive the remaining metadata
and assets by separately reviewed read-only commands.

Inspect receipt.json and individual receipts, independently hash the
saved bytes against the API digests, and retain an additional protected
backup. The downloaded release files use numeric IDs, not untrusted
asset names; use release.json to identify them. Compare the content of
the archived historical SHA256SUMS separately with the archived ROM's
hash. Do not execute or flash the binary, or extract unknown archives
without a separately reviewed safe archive reader.

Preserve an independent Git mirror (including the original tag) and
retained Actions logs, including run 46046616488, privately. Use
`gh api --paginate --slurp` to inventory run metadata, and
`gh run view RUN_ID --repo FaisalBiyari/Proxmox-GPU-P2P --log` to obtain
retained logs in the private backup; log access may be incomplete or
expired. Record missing logs and preserve their available metadata.
Never copy raw logs, generated profiles or host-specific ROMs into main.
Backups must not be used for public redistribution.

## B. Withdraw unapproved binary downloads (administrator)

Only after verifying a protected archive, review the current release and
each asset ID in GitHub. Withdraw the historical attached binary and its
checksum (or delete the release object, **not its tag**). Prefer keeping
the historical release notes with a clear withdrawal warning, without
assets, to help users who have already obtained the binary. A prerelease
flag or warning alone does not remove access.

Use the GitHub release UI to remove only the reviewed assets. Verify the
release page no longer offers the ROM/checksum. For Actions, inspect
the exact archived artifact IDs and delete the unapproved artifacts in
the corresponding run UI. Avoid bulk deletion of workflows or runs;
preserve evidence first. Re-query paginated release/asset and artifact
inventories and the tag reference. The release must no longer offer
unapproved binary assets, the artifact inventory must contain no
uncleared artifact, and the historical tag must retain its original SHA.
Record sanitized results; don't publish private backups. Deletion cannot
recall copies, caches or forks already obtained.

## C. Public history and distribution review

Inventory all reachable refs, commit trees, old workflows, binary blobs,
old deployment configs and retained logs. Scan the complete history
(including old tags and deleted-in-main files) for credentials, real
host identifiers, generated firmware profiles, and unapproved binary
material using a reviewed, version-pinned secret scanner in a private
analysis environment. Review false positives and separately screen
nonsecret infrastructure disclosures; do not publish raw findings.
If a credential is found, revoke/rotate it immediately and investigate
its use. History rewriting cannot revoke already distributed credentials.
Any history remediation or tag change requires a separately authorized
plan; never silently rewrite or reuse the old release tag.

Complete the file-specific upstream licensing review and independently
establish exact source-to-binary correspondence before authorizing any
new external firmware distribution. The current source can be visible
while these gates remain open; do not claim it is certified or cleared.

## D. Repository administration (owner)

Enable GitHub private vulnerability reporting if available and verify
the link in [SECURITY.md](../SECURITY.md) works. Review collaborator,
deploy-key and app access, token permissions, Actions settings (read-only
defaults, no automatic PR approval, allowlisted actions and full-SHA
pinning where supported), public fork workflow approvals and security
alerts/secret scanning where available. Use the smallest necessary
permissions. Do not attach production or hardware runners.

Protect main and release tags against unauthorized pushes, deletion and
force-pushes. The maintainer uses direct-to-main commits; do not silently
require PRs, remove authorized access, or create a broad bypass. A
required post-push check is not a pre-push gate. If checks must pass before
main advances, review a compatible verified-candidate branch workflow
with the owner first. Review applicable rules, actors and bypass
permissions, and verify the actual settings after changes.

## E. Closure checklist

- [ ] Verified private copies of historical assets and retained evidence;
  record any already expired/missing data.
- [ ] Historical binary and checksum withdrawn; old tag unchanged.
- [ ] Unapproved retained artifacts withdrawn; logs reviewed.
- [ ] Complete history, credential and infrastructure disclosure review.
- [ ] Remaining file-level licensing and source correspondence reviewed.
- [ ] Repository administrative protections verified.
- [ ] Public-facing status and security guidance consistent.
- [ ] Full CI passes at the final candidate SHA.

Do not close unresolved items on the strength of documentation or CI.
Stage 1 source audit can continue without physical hardware while the
administrator handles archival and governance. Physical qualification,
new release approval and deployment clearance remain separate gates.
