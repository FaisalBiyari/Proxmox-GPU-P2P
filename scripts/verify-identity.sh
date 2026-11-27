#!/usr/bin/env bash
# verify-identity.sh — run INSIDE THE GUEST. Verifies the identity-P2P stack:
#   1) each GPU kernel resource0 == expected identity address
#   2) amdgpu bound on every listed bus
#   3) no doorbell/kdb errors in dmesg
# Exit non-zero with a specific complaint on any failure.
#
# Usage: verify-identity.sh 2:0xc0000000000 3:0xc1000000000 ...
#        (bus:expected-bar0 pairs from scripts/gen-vm-args.py output)
# MIT licensed.
set -u
[ $# -ge 1 ] || { echo "usage: $0 bus:expected_bar0 [bus:expected_bar0 ...]" >&2; exit 2; }
fail=0
for spec in "$@"; do
  bus="${spec%%:*}"; want="${spec##*:}"
  d="0000:$(printf '%02x' "$bus"):00.0"
  res="/sys/bus/pci/devices/$d/resource"
  [ -e "$res" ] || { echo "$d MISSING"; fail=1; continue; }
  read -r r0 _ _ < "$res"
  got=$((r0)); wantv=$((want))          # bash parses 0x... natively, 64-bit safe
  drv=$(basename "$(readlink -f "/sys/bus/pci/devices/$d/driver" 2>/dev/null || echo none)")
  if [ "$got" = "$wantv" ]; then id_ok=IDENTITY-OK; else
    id_ok="MISMATCH got=$(printf 0x%013x "$got") want=$(printf 0x%013x "$wantv")"; fail=1
  fi
  [ "$drv" = "amdgpu" ] || fail=1
  echo "$d driver=$drv $id_ok"
done
if dmesg 2>/dev/null | grep -qiE "beyond doorbell aperture|PSP.*kdb|ring .*test failed"; then
  echo "DMESG: doorbell/PSP/ring errors present"; fail=1
else
  echo "dmesg clean"
fi
[ $fail -eq 0 ] && echo "VERIFY-IDENTITY: PASS" || echo "VERIFY-IDENTITY: FAIL"
exit $fail
