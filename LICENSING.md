# Licensing and redistribution

## Component boundaries

| Component | License / scope |
| --- | --- |
| Original host/guest tools, tests, example launchers, configuration templates, workflows and documentation | MIT (see LICENSE and LICENSES/MIT.txt) |
| SeaBIOS P2P patch, additions to pciinit.c, and firmware-specific generated header code | LGPL-3.0-only; retain existing upstream notices |
| Upstream SeaBIOS source and build tools | File-specific upstream terms, not a blanket MIT or LGPL relicensing |
| Built ROM | Modified SeaBIOS firmware with its applicable upstream terms and third-party notices; not MIT |
| External runtime/build dependencies | Their own licenses; not redistributed as part of the project's original tooling |

The MIT license for the generator does not grant MIT rights over the
SeaBIOS firmware into which its output is incorporated. Configuration
facts (such as PCI addresses) are not a claim of ownership over the
underlying hardware. Keep generated deployment profiles private when
they disclose real host topology.

The firmware changes target SeaBIOS commit
b52ca86e094d19b58e2304417787e96b940e39c6. The upstream pciinit.c
notice specifies GNU LGPL version 3 without an explicit later-version
option. The project uses LGPL-3.0-only for its additions rather than
granting rights it cannot establish for upstream code. LGPLv3 incorporates
GPLv3, so provide both license texts. Other upstream files retain their
original terms; see THIRD_PARTY_NOTICES.md. In particular, the source
tree includes separately licensed build tools. Do not replace their
notices with the firmware patch's SPDX identifier.

## Binary distribution gate

Before conveying any ROM outside the controlled development environment,
review its actual license and source correspondence. For a downloadable
modified firmware binary, the project's conservative distribution policy
is to provide the complete matching Corresponding Source alongside the
binary, with equivalent access and no additional source-access charge.
A link to an unmodified upstream repository, a patch by itself, or
a build log is not the complete source of a particular modified image.

The source package must include, as applicable:

- the exact complete upstream source tree used in that build, including
  all build scripts and original license/copyright notices;
- the applied modifications, modified source files, actual normalized
  build configuration, and the actual generated profile header;
- the profile input, generator and instructions/scripts needed to
  reproduce the covered firmware, including installation information
  where the license requires it;
- the project and upstream revision identifiers, modification notices,
  relevant toolchain/version metadata and binary/source checksums;
- copies of applicable license texts and third-party notices.

Do not publish source containing real host-specific BAR addresses unless
the administrator has reviewed and authorized disclosure. Instead, keep
the host-specific ROM and matching source private. A public example may
use a clearly labeled inert or synthetic profile, never a host-derived
image presented as universal firmware.

The CI workflow prepares matching source packages for its two test
variants. These packages are evidence for review, not a determination
that every licensing, source-provenance or hardware requirement has been
met. The workflow does not publish deployable ROMs or create releases.
Release integrity, actual source completeness, the third-party notice
review and hardware qualification are independent gates. The repository
is already public by maintainer decision; historical releases, retained
artifacts and source history must still be remediated and reviewed. Public
visibility is not a licensing clearance or approval to redistribute ROMs.

## Upstream notice inventory and review

The firmware CI packages include build-evidence/upstream-notices.json,
containing the pinned upstream revision, SHA-256 of every tracked upstream
file as present during the build, and matching notice lines. The separately
added firmware headers are retained in the modified tree and carry their
own SPDX notices. The inventory is deliberately not a license classifier;
no matching notice is not permission to redistribute. Review the original
file notices and applicable license texts, resolve ambiguous terms, and
record the decision for each covered component before external firmware
or complete upstream-source distribution. Preserve the reviewed evidence
with the exact release package. Do not treat a passing CI check as legal
clearance. CI artifact publication remains limited to private review.

## Historical v1.0.0

The legacy tag and attached ROM predate these controls. The recorded
upstream revision and patch are useful provenance, but the current
repository does not establish that the exact released binary has
complete matching source. The old release must not be exposed publicly
as a qualified or compliant binary distribution. Preserve its evidence
privately; archive and withdraw the historical release assets through a
separately verified release operation, and review retained Actions
artifacts and old tags. See [the remediation procedure](docs/50-public-exposure.md).
Do not substitute a newly built ROM for the historical asset.
Do not silently move the existing tag or substitute a different binary
under its original checksum.

## References

- SeaBIOS pinned source: https://github.com/coreboot/seabios/tree/b52ca86e094d19b58e2304417787e96b940e39c6
- GNU LGPLv3: https://www.gnu.org/licenses/lgpl-3.0.html
- GNU GPLv3, especially sections 4–6: https://www.gnu.org/licenses/gpl-3.0.html
- GNU GPLv2: https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
- SPDX identifiers: https://spdx.org/licenses/

This document describes the project's distribution policy; it is not
legal advice. Obtain appropriate legal review if the intended distribution
or the licensing of an upstream component is uncertain.
