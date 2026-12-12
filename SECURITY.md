# Security policy

## Supported scope

This public repository is an experimental source project. No physical GPU
configuration or deployable binary release is currently qualified. The
historical v1.0.0 ROM is not cleared for deployment or redistribution. See
[RELEASE.md](RELEASE.md), [COMPATIBILITY.md](COMPATIBILITY.md) and
[docs/90-safety.md](docs/90-safety.md).

The intended environment is a dedicated, trusted, reviewed Proxmox host and
trusted guest workloads. PCIe switch-local P2P and relaxed ACS policy can bypass
IOMMU isolation. Do not use this project as a multi-tenant security boundary.
Do not run unreviewed firmware or privileged scripts on production systems.

## Reporting a vulnerability

Use the repository's [private vulnerability reporting page](https://github.com/FaisalBiyari/Proxmox-GPU-P2P/security/advisories/new)
if GitHub private reporting is enabled. If unavailable, contact the maintainer
privately through an independently verified channel to arrange a confidential
report. Do not open a public issue containing an undisclosed vulnerability or
sensitive host details. No response-time or remediation SLA is promised.

Include the affected revision, component, impact, preconditions, a minimal
reproduction using synthetic or sanitized data, and any relevant logs after
removing identifiers and credentials. Do not attach generated deployment
profiles, host-specific ROMs, raw host topology, access tokens, private keys,
or production logs to public issues or pull requests. Never test PCI writes,
DMA isolation changes, or recovery operations against systems you do not
administer or have authorization to test.

For a suspected exposure of credentials, rotate or revoke them immediately;
removing content from Git history is not sufficient. For a suspected unsafe
hardware state, stop using the affected workflow and follow the approved
maintenance and recovery procedure; do not retry destructive operations.

The maintainer should triage reports privately, record affected revisions,
prepare regression tests on isolated runners, coordinate remediation and
disclosure, and publish a sanitized advisory when appropriate. A passing
offline test is not proof of physical safety or isolation.
