#!/usr/bin/env bash
# chassis-check.sh — PVE's own pci-bridge devices register pcie chassis_nr
# numbers. QEMU xio3130-downstream ports also register chassis slots, and
# collisions fail VM start with "Can't add chassis slot, error -16" naming an
# UNRELATED device (silent ownership is the trap). This script lists what your
# VM already uses so you can pick free chassis numbers for the virtual switch.
#
# Usage: chassis-check.sh <vmid>   (on the PVE host)
set -u
VM="${1:?usage: chassis-check.sh <vmid>}"
echo "== chassis_nr values claimed by VM $VM config:"
qm showcmd "$VM" 2>/dev/null | grep -oE "chassis_nr=[0-9]+" | sort -u || echo "  (none)"
echo
echo "Known PVE default: pci bridges auto-assign chassis_nr (observed: 4 on pci.4)."
echo "Recommended: use chassis=41..48 for xio3130-downstream ports (range avoids them)."
qm showcmd "$VM" 2>/dev/null | grep -oE "xio3130-downstream[^ ,]*,chassis=[0-9]+" || true
