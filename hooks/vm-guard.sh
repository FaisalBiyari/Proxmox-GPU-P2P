#!/usr/bin/env bash
# hooks/vm-guard.sh — PVE qm-hook (pre-start) for P2P GPU VMs. SAFETY CONTRACT:
#   * one VM at a time per GPU (vfio does not share)
#   * fail CLOSED if a GPU reports reset methods (reset_available non-empty on
#     some firmware means FLR/SBR paths can wedge GPU firmware mid-experiment)
#   * GPUs must be bound to vfio-pci before QEMU starts (we bind here)
#   * re-clear ACS at every start (platform/firmware re-latches at unpredictable
#     events; the clear is idempotent and cheap)
# Register in /etc/pve/qemu-server/hooks.conf (adapt names to your distro):
#   [ -hooksdescription p2p-gpu- ]
#   hooks: /var/lib/vz/snippets/vm-guard.sh
# Requires /etc/gpu-p2p.conf (GPUS, GPU_REGEX, P2P_VMIDS).
# NOTE: proven on Proxmox VE 9 hook semantics; on other hypervisors adapt the
# parsing section only — the guard logic is generic. MIT licensed.
set -u
VMID="$1"; PHASE="${2:-}"
. /etc/gpu-p2p.conf
[ "$PHASE" = "pre-start" ] || exit 0

# Collect GPU host BDFs this VM claims: config hostpci* entries + raw args.
CLAIMED=""
CFG="/etc/pve/qemu-server/$VMID.conf"
[ -f "$CFG" ] || exit 0
for line in $(grep -oE 'hostpci[0-9]+: [^ ]+' "$CFG" | awk '{print $2}'); do
  CLAIMED="$CLAIMED ${line%%;}"
done
ARGS=$(awk -F'"' '/^args:/{print $2}' "$CFG")
for m in $(echo "$ARGS" | grep -oE 'host=[0-9a-f:.]+'); do
  CLAIMED="$CLAIMED ${m#host=}"
done
CLAIMED=$(echo "$CLAIMED" | tr ' ' '\n' | grep -E '^[0-9a-f]{4}:' | sort -u)

# Filter to configured P2P GPUs only (other devices = normal PVE path)
P2P_CLAIMED=""
ALL_V620=$(lspci -nn | grep -oE '^[0-9a-f:.]+ .*'"$GPU_REGEX" | awk '{print "0000:"$1}')
for c in $CLAIMED; do
  echo "$ALL_V620" | grep -qx "$c" && P2P_CLAIMED="$P2P_CLAIMED $c"
done
if [ -z "$P2P_CLAIMED" ]; then
  logger -t gpu-p2p-guard "VM $VMID: no P2P GPUs claimed, pass-through OK"
  exit 0
fi

# Guard 1: this VMID must be whitelisted for P2P GPUs
ok=0; for v in $P2P_VMIDS; do [ "$v" = "$VMID" ] && ok=1; done
if [ "$ok" = 0 ]; then
  logger -t gpu-p2p-guard "VM $VMID claims P2P GPUs but is not in P2P_VMIDS — REFUSING"
  echo "gpu-p2p-guard: $VMID not whitelisted for P2P GPUs" >&2; exit 1
fi

# Guard 2: exclusive claim — no other running VM may hold our GPUs
for other in $P2P_VMIDS; do
  [ "$other" = "$VMID" ] && continue
  state=$(qm status "$other" 2>/dev/null | awk '{print $2}')
  if [ "$state" = "running" ]; then
    logger -t gpu-p2p-guard "another P2P VM ($other) is running — REFUSING $VMID"
    exit 1
  fi
done

# Guard 3: reset-method fail-closed + vfio bind
for g in $P2P_CLAIMED; do
  [ -e "/sys/bus/pci/devices/$g" ] || { logger -t gpu-p2p-guard "$g missing — REFUSE"; exit 1; }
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

# Guard 4: re-clear ACS (idempotent; firmware re-latches at unpredictable events)
/usr/local/sbin/gpu-p2p-acs-clear.sh 2>&1 | logger -t gpu-p2p-acs || true

logger -t gpu-p2p-guard "VM $VMID: P2P GPUs [$(echo $P2P_CLAIMED)] guard PASSED"
exit 0
