#!/usr/bin/env bash
# acs-clear.sh — clear PCIe ACS redirect bits on the switch chain above given GPUs
# so peer-to-peer TLPs traverse downstream ports instead of being redirected up.
# Walks UP from each GPU, writing the ACS capability register of every BRIDGE
# (switch ports / root ports). NEVER writes to endpoint devices — config-space
# writes to a live vfio-bound GPU can wedge its firmware (see docs/90-safety.md).
#
# Usage:  acs-clear.sh --gpus 0000:26:00.0,0000:29:00.0 [--dry-run] [--verbose]
#         acs-clear.sh --from-conf          # GPUS from /etc/gpu-p2p.conf
# Requires: root, pciutils (setpci). MIT licensed.
set -u
GPUS="" DRY=0 VERBOSE=0
while [ $# -gt 0 ]; do case "$1" in
  --gpus) GPUS="$2"; shift 2;;
  --from-conf) . /etc/gpu-p2p.conf; GPUS="${GPUS// /,}"; shift;;
  --dry-run) DRY=1; shift;;
  --verbose) VERBOSE=1; shift;;
  *) echo "unknown arg: $1" >&2; exit 2;;
esac; done
[ -n "$GPUS" ] || { echo "usage: acs-clear.sh --gpus <bdf,bdf,...>" >&2; exit 2; }

CHAINS=""
for g in ${GPUS//,/ }; do
  [ -e "/sys/bus/pci/devices/$g" ] || { echo "skip $g (absent)" >&2; continue; }
  cur=$(basename "$(dirname "$(readlink -f "/sys/bus/pci/devices/$g")")" 2>/dev/null)
  while : ; do
    case "$cur" in [0-9a-f]*:*.*) ;; *) break;; esac
    [ "$cur" = "0000:00:00.0" ] && break
    [ -e "/sys/bus/pci/devices/$cur" ] || break
    CHAINS="$CHAINS $cur"
    # stop if we hit another vfio-bound device's bridge chain owner (root complex)
    cur=$(basename "$(dirname "$(readlink -f "/sys/bus/pci/devices/$cur")")" 2>/dev/null)
  done
done
CHAINS=$(echo "$CHAINS" | tr " " "\n" | grep -v "^$" | sort -u)
[ -n "$CHAINS" ] || { echo "no bridges discovered" >&2; exit 1; }

rc=0
for b in $CHAINS; do
  cap=$(setpci -s "$b" ECAP_ACS+0x6.w 2>/dev/null) || { echo "  no ACS cap on $b"; continue; }
  # keep/set bit0 (Source Validation); clear bits 1-4 (the redirect/translation
  # controls that force P2P TLPs upstream). Verified transformation: 001d -> 0001.
  want=$(printf "%04x" $(( 0x$cap & ~0x1e | 1 )))
  if [ "$cap" = "$want" ]; then
    [ "$VERBOSE" = 1 ] && echo "  $b ACS=$cap ok"
    continue
  fi
  if [ "$DRY" = 1 ]; then
    echo "  WOULD CLEAR $b: $cap -> $want"
  else
    echo "  CLEAR $b: $cap -> $want"
    setpci -s "$b" ECAP_ACS+0x6.w="$want" || rc=1
  fi
done
exit $rc
