#!/usr/bin/env bash
# hooks/vm-guard.sh — PVE qm-hook (pre-start) for P2P GPU VMs. SAFETY CONTRACT:
#   * config-declared GPU ownership per VM (OWNER_<vmid> in /etc/gpu-p2p.conf)
#   * cross-VM exclusion PER SET: VMs owning disjoint GPU sets may run
#     CONCURRENTLY; claiming a GPU whose owner-VM is RUNNING is REFUSED
#     (learned the hard way: a vacuous guard that resets live GPUs
#     mid-benchmark is worse than none)
#   * fail CLOSED if a GPU reports reset methods (reset_available non-empty —
#     FLR/SBR paths there can wedge GPU firmware mid-experiment)
#   * BAR0 must be host-assigned before a P2P VM may start
#   * GPUs bound to vfio-pci here (before QEMU starts)
#   * re-clear ACS at every start (idempotent; firmware re-latches unpredictably)
# Register: /etc/pve/qemu-server/hooks.conf ->
#   [ -hooksdescription p2p-gpu- ]
#   hooks: /var/lib/vz/snippets/vm-guard.sh
# Requires /etc/gpu-p2p.conf — see etc/gpu-p2p.conf in this repo for the
# GPUS / SET_x / OWNER_<vmid> format. Proven on Proxmox VE 9 hook semantics;
# on other hypervisors adapt the parsing section only — guard logic is generic.
# MIT licensed.
set -u
VMID="$1"; PHASE="${2:-}"
. /etc/gpu-p2p.conf
[ "$PHASE" = "pre-start" ] || exit 0
CFG="/etc/pve/qemu-server/$VMID.conf"
[ -f "$CFG" ] || exit 0
logger -t gpu-p2p-guard "VM $VMID pre-start"

# CLAIMED = hostpci* entries + raw args hosts.
# NOTE: qm stores args lines UNQUOTED — an awk -F'"' style parse silently
# yields nothing and the whole guard becomes vacuous (true story).
CLAIMED=$( (grep -oE 'hostpci[0-9]+: [0-9a-f:.]+' "$CFG" | awk '{print $2}'; \
            sed -n 's/^args: //p' "$CFG" | grep -oE 'host=[0-9a-f:.]+' | sed 's/host=//') \
          | sort -u)

# Filter to configured P2P GPUs (other passed devices = normal hypervisor path)
P2P_CLAIMED=""
ALL_GPU=$(lspci -nn | grep -oE '^[0-9a-f:.]+ .*'"$GPU_REGEX" | awk '{print "0000:"$1}')
for c in $CLAIMED; do echo "$ALL_GPU" | grep -qx "$c" && P2P_CLAIMED="$P2P_CLAIMED $c"; done
[ -n "$P2P_CLAIMED" ] || { logger -t gpu-p2p-guard "VM $VMID: no P2P GPUs claimed, pass"; exit 0; }

# word-list containment. NOT `echo "$LIST" | grep -qx x` — that matches whole
# lines and never matches a space-separated list (true story #2).
in_set(){ local x; for x in $2; do [ "$x" = "$1" ] && return 0; done; return 1; }

# Ownership: VM must claim ONLY GPUs from its declared set
ownvar="OWNER_$VMID"; own="${!ownvar:-}"
if [ -z "$own" ]; then
  logger -t gpu-p2p-guard "VM $VMID claims GPUs but no OWNER_$VMID in /etc/gpu-p2p.conf — REFUSE"
  exit 1
fi
eval "MINE=\${$own}"
for c in $P2P_CLAIMED; do
  in_set "$c" "$MINE" || { logger -t gpu-p2p-guard "VM $VMID claims $c NOT in its set $own — REFUSE"; exit 1; }
done

# Cross-VM exclusion (set-aware): refuse only if a RUNNING VM's set OVERLAPS.
for other in $P2P_VMIDS; do
  [ "$other" = "$VMID" ] && continue
  [ "$(qm status "$other" 2>/dev/null | awk '{print $2}')" = "running" ] || continue
  ovar="OWNER_$other"; oset="${!ovar:-}"
  [ -n "$oset" ] || continue
  eval "OTHERS=\${$oset}"
  for c in $P2P_CLAIMED; do
    if in_set "$c" "$OTHERS"; then
      logger -t gpu-p2p-guard "GPU $c held by RUNNING VM $other ($oset) — REFUSE $VMID"
      exit 1
    fi
  done
done

# Safety: BAR0 assigned + reset-method fail-closed + vfio bind
for g in $P2P_CLAIMED; do
  [ -e "/sys/bus/pci/devices/$g" ] || { logger -t gpu-p2p-guard "$g missing — REFUSE"; exit 1; }
  r0=$(awk 'NR==1{print $1}' "/sys/bus/pci/devices/$g/resource" 2>/dev/null || echo 0x0)
  [ "$r0" != "0x0" ] || { logger -t gpu-p2p-guard "$g BAR0 UNASSIGNED — REFUSE (bars-rescan)"; exit 1; }
  rst=$(cat "/sys/bus/pci/devices/$g/reset_available" 2>/dev/null || echo "")
  if [ -n "$rst" ]; then
    logger -t gpu-p2p-guard "$g reset_available=$rst violates safety contract — REFUSE (see docs/90-safety.md)"
    exit 1
  fi
  driver=$(basename "$(readlink -f "/sys/bus/pci/devices/$g/driver" 2>/dev/null || echo none)")
  if [ "$driver" != "vfio-pci" ]; then
    echo vfio-pci > "/sys/bus/pci/devices/$g/driver_override"
    [ "$driver" != "none" ] && echo "$g" > "/sys/bus/pci/devices/$g/driver/unbind"
    echo "$g" > /sys/bus/pci/drivers_probe
    driver=$(basename "$(readlink -f "/sys/bus/pci/devices/$g/driver" 2>/dev/null || echo none)")
    [ "$driver" = "vfio-pci" ] || { logger -t gpu-p2p-guard "$g bind to vfio failed ($driver) — REFUSE"; exit 1; }
  fi
done

# Re-clear ACS (idempotent; covers re-latch after any intervening PCI event)
/usr/local/sbin/gpu-p2p-acs-clear.sh 2>&1 | logger -t gpu-p2p-acs || true

logger -t gpu-p2p-guard "VM $VMID: set $own [$(echo $P2P_CLAIMED)] guard PASSED"
exit 0
