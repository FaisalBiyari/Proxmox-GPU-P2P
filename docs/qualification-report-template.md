# Private hardware qualification report template

**Keep the completed report and raw evidence outside Git.** This file is an
empty template, not evidence of a successful run. Replace placeholders with
observed values; never supply guessed data. Use PASS, FAIL, BLOCKED,
NOT TESTED or N/A with reasons and evidence references. Stop on a failed
required gate. Follow [49-hardware-qualification.md](49-hardware-qualification.md).

## 1. Scope, provenance and authorization

| Field | Observed value |
| --- | --- |
| Date / timezone / operator / reviewer | |
| Exact project commit / clean checkout | |
| Successful qualification workflow URL and attempt at that commit | |
| Pinned upstream revision / actual source tree hash or manifest | |
| Host platform / BIOS or EFI version / CPU / RAM | |
| PVE, QEMU, host kernel, boot parameters and IOMMU configuration | |
| Guest OS, kernel, amdgpu firmware, ROCm, HIP, PyTorch, RCCL, vLLM | |
| Toolchain versions and actual ROM/benchmark build commands | |
| Intended tested operating modes (solo, concurrent, serving, recovery, services) | |
| Separate maintenance / reboot / cold boot / rollback authorizations | |
| Console and full power recovery readiness | |
| Backup location / original known-good configuration | |
| Preapproved throughput and correctness acceptance criteria, if any | |

Never include secrets, private network addresses, serial numbers, sensitive
model prompts or credentials in a public summary. Keep any necessary raw
host identifiers and private deployment files in restricted storage.

## 2. Host inventory and installation

Attach the private full host inventory and both current/pending VM configs,
actual PCI topology, affected IOMMU groups, VFIO and reset-interface state,
assigned BAR resources and initial kernel/service diagnostics. List all
affected and unrelated endpoints. Identify the exact selected GPU functions;
do not infer the current inventory from the historical example.

| Check | Status | Evidence / reason |
| --- | --- | --- |
| All maintenance prerequisites / idle workload / start exclusion | | |
| Independent backups and previous ACS state captured/restored | | |
| Transactional installer and installed hashes/modes | | |
| Existing configuration preserved; no implicit activation | | |
| Complete unique owner sets and disjoint chains | | |
| Current/pending and live claims consistent | | |
| VFIO, reset interfaces, IOMMU and assigned BAR preflight | | |
| ACS allowlist, dry-run, original/desired/observed controls | | |
| Nonapproved bridge controls unchanged | | |
| BAR recovery disabled or healthy-map no-op check | | |
| Naturally occurring missing-BAR recovery, if authorized | | |
| Recovery marker/readiness and before/after inventories | | |

For every affected bridge, attach original, desired and observed ACS control
words and the supported capability bits. Record approved scope and changes,
not just a final PASS string. If an optional recovery branch was not executed,
report NOT TESTED, not PASS; keep the branch disabled if unqualified.

## 3. Per-set deployment evidence

Complete once per tested owner/set, and repeat or reference the unchanged
evidence for each later boot.

| Field | Set A | Set B |
| --- | --- | --- |
| Actual VMID / owner set | | |
| GPU count / PCI and subsystem identities / architecture | | |
| Physical chain / link width and speed | | |
| Guest Q35 machine / RAM / address bits / reserved end | | |
| host-map, profile, header and generated-args hashes | | |
| Guest manifest v2 and independently recorded digest | | |
| Build source/config/header evidence / independently recorded build and deployed ROM digests | | |
| Complete private bundle inventory / absence of pending markers | | |
| Bundle / effective-command / ownership verification status | | |
| Shared configuration digest / pre- and post-ACS bundle checks | | |
| Host boot ID / guest boot ID | | |
| Fresh firmware log and readback evidence | | |
| Guest identity JSON report / kernel and KFD/DRM review | | |

Repeat the following row for every GPU function; attach full bridge window
comparison. All addresses and sizes must agree with the reviewed manifest.

| Set | Host BDF | Guest BDF | Expected/actual BAR0 base and size | Expected/actual doorbell base and size | HIP ordinal/BDF | RCCL rank/pre-collective HIP BDF/decoded log BDF | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| | | | | | | | |

Record the complete firmware aperture and upstream/downstream windows,
inclusive/exclusive boundary conventions, host and guest checks, and exact
fresh log locations. Do not conflate matching IDs with physical mapping proof.

## 4. Raw peer and collective validation

Repeat rows for every invocation, seed, set and operating mode (solo or
concurrent). Record exact CLI, binary hash, timings, exit status and log
references. Include the manifest-bound raw v2 evidence receipts and
matching log hashes, pre/post guest identity reports, per-pair and per-mode
bandwidth summaries and every rank's collective receipts/logs in attachments.

| Set/mode/boot | Test and parameters | Expected counts | Observed counts | Wrong/nonfinite | Exit / PASS | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| | Raw smoke: 4 GPUs, 1 MiB, iters 1, warmup 0 | 12 pairs, 36 verified, 36 timed | | | | |
| | Raw full: 4 GPUs, 512 MiB, iters 3, warmup 1 | 12 pairs, 144 verified, 108 timed | | | | |
| | Raw full, second seed | same as full | | | | |
| | RCCL smoke: 4 ranks, 1 MiB, iters 2, warmup 1 | 3 trials, 2 timed, 262144 words/rank/trial | | | | |
| | RCCL full: 4 ranks, 256 MiB, iters 30, warmup 5 | 35 trials, 30 timed, 67108864 words/rank/trial | | | | |
| | RCCL v3 numerical identity (each run) | Reviewed digest, all-rank ordered PCI map and loaded HIP runtime agreement | | | | |
| | Transport evidence audit (each RCCL run) | Complete direct-channel evidence, each rank matches its pre-collective HIP BDF | | | | |

| Set/mode | Test and workload | Min / median / max | Units | Matched baseline and comparison | Evidence |
| --- | --- | --- | --- | --- | --- |
| | Raw peer-copy | | GiB/s | | |
| | Raw SM-store | | GiB/s | | |
| | Raw SM-load | | GiB/s | | |
| | RCCL algobw | | GiB/s | | |
| | RCCL normalized busbw | | GiB/s | | |

Attach individual pair/mode results rather than only pooled summaries.
For claims of physical switch-local routing, describe the independent
measurement mechanism, counter source, scope, units, timed interval,
matched idle and redirected measurements, background traffic and limits.
Use UNCONFIRMED if no adequate independent route evidence exists. Do
not equate normalized busbw with physical link bandwidth or a specific
DMA engine. Never use this as evidence of tenant isolation.

## 5. Serving and concurrency

| Field | Set A solo | Set B solo | Both concurrent |
| --- | --- | --- | --- |
| Model revision / weight manifest digest / reviewed code trust | | | |
| Dtype / TP / memory utilization / context / concurrency | | | |
| Exact ROCm/vLLM environment and workload parameters | | | |
| Reviewed model/runtime hashes and structural path checks | | | |
| Trusted launch identity / same boot and accepted socket ownership | | | |
| Authentication check / valid known inference | | | |
| Serving communicator transport review | | | |
| TTFT / decode tok/s / aggregate tok/s / peak VRAM | | | |
| Repeated trials / variation / baseline comparability | | | |
| Worker teardown and diagnostics | | | |

Attach raw performance logs and reviewed correctness evidence without
credentials or sensitive prompt/response content. Note remote gateway
testing separately; local serving PASS does not qualify remote exposure.

## 6. Lifecycle, persistence and restoration

| Scenario | Host/guest boot IDs | Status | Evidence / reason |
| --- | --- | --- | --- |
| Both sets qualified individually before concurrency | | | |
| Both sets concurrent, raw and collective phases | | | |
| Concurrent serving (if in scope) | | | |
| Two additional controlled stop/start cycles per owner | | | |
| Controlled warm host reboot | | | |
| Controlled cold host boot | | | |
| Approved service ordering and actual readback | | | |
| Optional natural missing-BAR recovery | | | |
| Fresh host, firmware, guest and numerical/transport smoke after boot | | | |
| Explicit ACS restoration and original managed-bit verification | | | |
| Ordinary VM configuration and hook restoration | | | |
| Installer rollback and original file hash/mode verification | | | |
| Known-good behavior after restoration (or requalified candidate) | | | |

Record every error, timeout, unexpected reset, blocked process, changed
inventory, kernel diagnostic and refusal. Preserve evidence; do not
suppress diagnostics, bypass the guard or erase recovery markers.

## 7. Final scope and decision

- Exact configuration and operating modes qualified:
- Required gates failed/blocked:
- Optional paths not tested and left disabled:
- Physical route: independently confirmed / UNCONFIRMED (explain):
- Measured matched performance comparison, or NOT TESTED:
- Final host state and independent verification:
- Remaining risk and remediation:
- Reviewer decision: qualified for explicitly described scope / not qualified:
- Raw evidence manifest (SHA-256, file sizes, collection time):
- Approved sanitized public summary (separate file; no private profiles):
- Review date and reviewer:

Passing CI and this hardware protocol do not authorize publication.
See [../RELEASE.md](../RELEASE.md) for independent historical-release,
licensing and provenance gates.
