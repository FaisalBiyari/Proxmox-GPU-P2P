# 34 · Safe defaults and deployment configuration

The shipped etc/gpu-p2p.conf is deliberately inert. No PCI addresses, device
IDs, owners, bridge lists or BAR sizes are populated. All authorization flags
are NO. Cloning the repository or installing the template does not authorize
hardware changes. Do not enable services, register a hook or boot a patched
ROM just because the offline schema check passes.

## Install without overwriting

Use the transactional installer in [33-installation.md](33-installation.md).
It installs the inert template only if the configuration is absent and
preserves existing configuration bytes and permissions. Install all
companions together in the required maintenance window.

Use a root-owned regular file, mode 0600 or 0644, not group/world writable.
Literal assignments only; no shell execution or expansion. Unknown keys,
invalid flags, duplicate keys and inconsistent ownership are refused.
Missing or unreadable configuration is an error, not activation.

## Host-specific preparation

Read [90-safety.md](90-safety.md). Use only a trusted administrative domain.
Inspect the actual PCI topology and populate GPUS, GPU_REGEX and P2P_VMIDS.
Add exactly one SET_<name> and OWNER_<VMID> per owner. Sets must partition
GPUS, and PCI slots cannot be shared between owners. Use full lowercase BDFs.
GPU_REGEX must match the reviewed device identities. Review the optional
BAR size and recovery settings per [37-bar-recovery.md](37-bar-recovery.md)
and the ACS allowlists per [36-acs-policy.md](36-acs-policy.md).
Generate, build, seal and verify a per-VM deployment bundle as in
[32-generator.md](32-generator.md). The historical lab ROM is not a generic
image. The pre-start hook requires a matching sealed bundle for every
managed VM.

Validate offline:

```sh
sudo python3 -I hooks/vm-guard.py --validate-config /etc/gpu-p2p.conf
```

This checks schema, ownership and static consistency without accessing PCI
hardware or querying QEMU/PVE. It does not certify hardware compatibility,
BAR assignment, ACS topology, ROM correctness or performance. Discovery
and dry-run can be used before master authorization.

| Setting | Default | Purpose |
|---|---|---|
| P2P_ENABLED | NO | Master authorization for managed startup and hardware-changing apply |
| ACS_TRUSTED_SINGLE_OWNER | NO | Separate acceptance of relaxed DMA isolation |
| BAR_RESCAN_ENABLED | NO | Separate opt-in for optional destructive BAR recovery |

Enable the master flag only after review with affected workloads stopped.
Accept ACS risk explicitly; leave recovery disabled unless necessary and
qualified. Every operation still performs independent hardware checks.
When recovery is enabled its configuration must include at least one
complete target. Installing unit files is inert; do not enable or start boot services until qualified.

With the empty template, the normal ACS and BAR service invocations do
no PCI work. Explicit check or restore with no configured targets is
refused. A mistakenly attached VM hook refuses explicit PCI claims when
the registry is empty; a VM without PCI claims can continue. A populated
registry with master authorization NO refuses managed GPU startup.
Unrelated VMs without managed claims are not blocked by this flag.
Unhooked VMs and privileged operations are outside this interlock.

## Migration and deactivation

[examples/reference-lab.conf](../examples/reference-lab.conf) preserves the
previous lab inventory (both sets, owners, GPU IDs, BAR size, historical
root-port reference). It is not an installable authorization: all flags
are NO and actual approved bridge/recovery manifests are intentionally empty.

Back up existing config and scripts and migrate using [33-installation.md](33-installation.md)
with all local VMs and workloads stopped. Retain verified host-specific settings; do not overwrite them
with the empty template. Add P2P_ENABLED=YES only after review. The legacy
BAR0_ROOTPORT value is obsolete; remove it and use explicit per-set
recovery manifests if needed. Install companion scripts together and
regenerate a sealed deployment bundle for each managed VM.

To deactivate, stop affected VMs, prevent automatic starts, disable the
optional services, restore recorded ACS state while retaining the original
ownership and bridge lists, then remove authorization as appropriate.
Restore remains possible with the master/ACS flags NO. An empty registry
with an outstanding ACS journal or rescan failure marker is refused.
Do not clear ownership while recovery data remains. Turning flags off
does not stop VMs, undo previous writes or restore DMA isolation.
Do not delete recovery records to bypass safety checks.
