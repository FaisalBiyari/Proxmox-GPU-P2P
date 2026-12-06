#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Proxmox hook entrypoint. Install the companion Python guard as documented.
set -eu
if [ "$#" -lt 2 ]; then
    echo "gpu-p2p-guard: expected VMID and phase" >&2
    exit 2
fi
[ "$2" = pre-start ] || exit 0
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
exec /usr/bin/python3 -I /usr/local/sbin/gpu-p2p-vm-guard.py "$1" "$2"
