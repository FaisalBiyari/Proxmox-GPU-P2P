# 36 · ACS policy, security and restoration

## Security boundary

This deliberately relaxes PCIe Access Control Services (ACS). Switch-local
peer DMA can bypass the root complex and IOMMU. An enabled IOMMU, VFIO
binding, Source Validation and distinct reported IOMMU groups do NOT
guarantee isolation; Linux may have formed those groups before the ACS
changes. Treat each affected physical subtree as a single trusted domain.
Never use this for mutually untrusted tenants or devices. Separate GPU
ownership and physical chains are administrative safeguards, not a security
certification.

## Install and configure

Start with [34-configuration.md](34-configuration.md). Read-only discovery and
dry-run can be used before master authorization. ACS application and policy
check require P2P_ENABLED=YES and explicit ACS risk acceptance. Restoration
does not require either flag to be YES.

Stop affected VMs and workloads, prevent concurrent VM starts and PCI
hotplug/rescans, and arrange console access. Install all host companions using [33-installation.md](33-installation.md).
With the installation complete and affected workloads stopped, discover as root:

```sh
/usr/local/sbin/acs-clear.sh --from-conf --discover
```

Discovery is read-only for PCI configuration space. Review candidates against
the actual physical PCI tree (lspci -D -t). A candidate with foreign
descendants is ineligible. Never copy bridge addresses from another machine.
In /etc/gpu-p2p.conf specify the reviewed, necessary ACS-capable bridges using
full lowercase BDFs, per owner set; for example the following empty lists
must be filled before writes are allowed:

```sh
ACS_BRIDGES_SET_A=""
ACS_BRIDGES_SET_B=""
# Set YES only after accepting the security boundary described above.
ACS_TRUSTED_SINGLE_OWNER="NO"
```

All endpoints below each approved bridge must belong to that owner's GPU
slots and be bound to vfio-pci; their IOMMU groups must not contain unrelated
endpoints or bridges outside the dedicated chain. Unlisted ancestors remain
untouched; if required redirect controls remain enabled there, P2P may be
slower or unavailable. Do not widen the scope to unrelated hardware.

```sh
/usr/local/sbin/acs-clear.sh --from-conf --dry-run
/usr/local/sbin/acs-clear.sh --from-conf
/usr/local/sbin/acs-clear.sh --from-conf --check
```

--gpus selects the entire owner set(s) containing the requested configured
GPU BDFs. The guard scopes its call to the starting VM's set; a different
disjoint set may keep running. Apply/restore require selected owners stopped
and no QEMU PID file (including a dangling symlink). The selected owners
are rechecked before every forward register operation, after readback,
and before each rollback write. The helper also checks the stable bounded
configuration snapshot, boot identity and applicable recovery interlocks
at those boundaries. A pre-start caller supplies its canonical configuration
SHA-256; mismatch refuses before topology inspection or any write. If late
configuration drift prevents safe rollback, retain the complete journal
and stop further register writes. Do not race manual operations against starts, hotplug,
rescans, configuration changes or other register writers. The ACS lock
serializes ACS operations, not arbitrary QEMU or administrator activity.
All affected devices must be idle and under the registered owner's control.

## Register policy

Read the standard ACS extended capability (ID 0x000d). Preserve the tested
lab policy: clear advertised Translation Blocking, Request Redirect,
Completion Redirect and Upstream Forwarding (mask 0x001e); enable
advertised Source Validation (0x0001). Preserve other bits, including
Egress Control and Direct Translated P2P. The original reference value
0x001d becomes 0x0001 when supported; other hardware may legitimately have
different values. Use --check rather than a universal magic value.

Only the two-byte ACS control word on approved PCI-to-PCI bridges is
written; no endpoint configuration writes, resets, driver unbinds or
rescans. Writes and final values are read back. The root-only per-boot
journal /run/proxmox-gpu-p2p/acs-state.json saves the first observed control
values before changes, not assumed firmware defaults. The journal reader
requires a bounded private 0600 record, unique JSON keys and strict
version/bridge metadata. A failure attempts rollback of attempted writes,
including partial writes, only while all selected owners are confirmed
stopped. Late activity or a failed rollback operation stops further
writes; retain the full journal and investigate offline with console
access. Do not assume the previous policy was restored.

## Restore

In a maintenance window stop affected VMs, prevent concurrent starts and
disable the ACS service before removing the policy:

```sh
systemctl disable --now gpu-p2p-acs-clear.service
/usr/local/sbin/acs-clear.sh --from-conf --restore
```

Restore only managed bits to their recorded original values, preserving
unrelated current bits. Keep ownership and allowlists unchanged until
restoration succeeds. The journal is bound to the boot and observed bridge
identity, config inode and ACS capability; changed topology/identity or
unexpected register drift requires manual review. Do not delete the journal
to bypass refusal. The journal is volatile across reboot; copy it to a
secure administrative backup if needed. A warm reboot is not proof of
restored isolation. If the original state was already modified, restore
does not guarantee platform defaults. Recover offline (potentially a cold
power cycle) and verify platform isolation independently.

## Boot integration

After verified manual application and hardware qualification, explicitly enable
the installed systemd unit as described in [33-installation.md](33-installation.md).
The unit requires an active pve-cluster.service, orders after udev and optional
PCI recovery, and before pve-guests.service when scheduled. It does not pull
in PCI recovery. An incomplete installation transaction prevents activation. The pre-start hook rechecks ACS; ordering alone does
not propagate failures. When optional BAR recovery is enabled, ACS apply
requires its boot/config readiness and current BAR0 map. An incomplete PCI
recovery marker blocks apply/restore. Restore recorded ACS state before
intentional PCI removal; see [37-bar-recovery.md](37-bar-recovery.md).
Stopping the unit does not automatically restore
ACS because affected VMs may still be running.

## Testing

```sh
python3 -m unittest discover -s tests -p test_acs_policy.py -v
```

Synthetic tests do not access live PCI hardware. Host qualification of
readback, restoration, topology and P2P performance remains mandatory.
