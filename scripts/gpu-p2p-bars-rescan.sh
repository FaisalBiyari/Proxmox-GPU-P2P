#!/usr/bin/env bash
# gpu-p2p-bars-rescan.sh — some platforms' firmware skips BAR assignment for
# devices under specific hotplug/secondary root ports at cold boot (symptom:
# 32G-BAR GPUs with resource0 = 0). Force re-enumeration of that subtree so the
# kernel assigns BARs. Runs BEFORE the ACS clear unit (that unit must be last:
# rescan re-initializes bridges with firmware-default ACS).
# Scoped to BAR0_ROOTPORT from /etc/gpu-p2p.conf — touching unrelated buses can
# disturb other devices. MIT licensed.
set -u
. /etc/gpu-p2p.conf
[ -n "${BAR0_ROOTPORT:-}" ] || { echo "BAR0_ROOTPORT empty — unit disabled"; exit 0; }

missing=0
for g in $GPUS; do
  r0=$(awk 'NR==1{print $1}' "/sys/bus/pci/devices/$g/resource" 2>/dev/null || echo 0x0)
  [ "$r0" = "0x0" ] && { echo "$g BAR0 unassigned"; missing=1; }
done
if [ "$missing" = 0 ]; then
  echo "all BAR0s assigned; nothing to do"
  exit 0
fi

echo "remove+rescan subtree under $BAR0_ROOTPORT"
echo 1 > "/sys/bus/pci/devices/$BAR0_ROOTPORT/remove"
sleep 2
echo 1 > "/sys/bus/pci/rescan"
sleep 5

bad=""
for g in $GPUS; do
  r0=$(awk 'NR==1{print $1}' "/sys/bus/pci/devices/$g/resource" 2>/dev/null || echo 0x0)
  [ "$r0" = "0x0" ] && bad="$bad $g"
  # optional: verify amdgpu did not steal devices we expect for vfio later
done
if [ -n "$bad" ]; then
  echo "STILL UNASSIGNED:$bad"
  echo "HINT: try 'pci=realloc' kernel cmdline, or rescan the parent bus."
  exit 0   # do not block boot; ACS/guard units still run, VM start will fail-closed
fi
echo "BARs assigned OK"
# GPUs may have come back bound to default driver; bind to vfio-pci now.
for g in $GPUS; do
  driver=$(basename "$(readlink -f "/sys/bus/pci/devices/$g/driver" 2>/dev/null || echo none)")
  if [ "$driver" != "vfio-pci" ] && [ -e "/sys/bus/pci/devices/$g/driver_override" ]; then
    echo vfio-pci > "/sys/bus/pci/devices/$g/driver_override" 2>/dev/null
    [ -n "$driver" ] && echo "$g" > "/sys/bus/pci/devices/$g/driver/unbind" 2>/dev/null
    echo "$g" > /sys/bus/pci/drivers_probe 2>/dev/null
  fi
done
echo "done"
