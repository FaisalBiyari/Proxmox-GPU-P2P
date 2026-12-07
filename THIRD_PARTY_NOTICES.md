# Third-party notices

Copyright in the original Proxmox-GPU-P2P tooling and documentation:
Copyright (c) 2026 Faisal Biyari. See LICENSES/MIT.txt. This notice is not
a claim of ownership over third-party works.

## SeaBIOS

- Upstream: https://github.com/coreboot/seabios
- Exact base: b52ca86e094d19b58e2304417787e96b940e39c6
- Upstream license documents: COPYING (GNU GPLv3), COPYING.LESSER
  (GNU LGPLv3). The identical documents are included in LICENSES/.
- Modified upstream file: src/fw/pciinit.c, originally copyright
  (C) 2008 Kevin O'Connor and (C) 2006 Fabrice Bellard. Its header
  states GNU LGPLv3. The original notices are retained in the patched
  source; the patch marks the project changes and date.
- Added firmware files: src/fw/p2p-identity.h and src/fw/p2p-profile.h.
  Project modifications are licensed LGPL-3.0-only.

The full corresponding-source tree retains every upstream file, including
copyright notices, original license terms, and separately licensed
material. The following are examples found in the pinned tree, not an
exhaustive reclassification of its 279 tracked files:

| Upstream component | Upstream notice |
| --- | --- |
| scripts/kconfig/ (e.g. conf.c) | Linux Kconfig build tools; GPLv2 notices, including copyright (C) 2002 Roman Zippel |
| scripts/buildversion.py | Copyright (C) 2015 Kevin O'Connor; GPLv3 |
| src/fw/lzmadecode.c and .h | Igor Pavlov, LZMA SDK 4.40, LGPL or CPL with explicit linking exception |
| src/fw/xen.c | Copyright (C) 2011 Citrix Systems; LGPLv3 |
| src/sha1.c | IBM Corporation; LGPLv3 |
| src/sha256.c (and related upstream SHA code) | IBM Corporation; BSD notice referring to the OSI BSD license |
| src/hw/pci_regs.h | Drew Eckhardt, Martin Mares; preserve original notice |

The GPLv2 text is provided for separately licensed build-tool source.
The LZMA and BSD notices are retained verbatim in the source tree;
do not infer a more specific license variant or remove exceptions
based only on this summary. Review all applicable file-specific
notices, including any referenced license texts not included by
upstream, before external distribution of a complete upstream tree
or firmware image. This is a remaining release-review gate, not an
assertion that upstream source has a single license.

## External dependencies

The project invokes or interoperates with the following independently
installed software. They are not vendored by the original MIT tools.
The CI environment installs dependencies; the project does not
relicense or convey their executables in a ROM/source package.

| Dependency | Upstream license reference |
| --- | --- |
| Proxmox VE / QEMU | https://www.proxmox.com/en/about/licenses and https://www.qemu.org/docs/master/about/license.html |
| ROCm HIP / RCCL | https://github.com/ROCm/HIP and https://github.com/ROCm/rccl (repository and component licenses) |
| PyTorch | https://github.com/pytorch/pytorch/blob/main/LICENSE |
| vLLM | https://github.com/vllm-project/vllm/blob/main/LICENSE |
| GNU build tools, Python, systemd, Linux and distribution packages | licenses of the exact installed packages |
| GitHub Actions checkout/upload-artifact | https://github.com/actions/checkout and https://github.com/actions/upload-artifact |

Model weights, tokenizer data and model code have independent terms.
The example does not supply, download or license a model. Review the
model license separately. No upstream project endorses this project.

See LICENSING.md for the distribution gate and historical-release limits.
