#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Compatibility entrypoint for the complete maintenance-only effective check.
# Never report a free chassis range from an unsuccessful qm showcmd.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
if [[ $# != 1 || ! $1 =~ ^[1-9][0-9]{2,8}$ ]]; then
    echo 'Usage: chassis-check.sh VMID (stopped VM, reviewed sealed bundle, host maintenance only)' >&2
    exit 2
fi
echo 'Inspecting the reviewed bundle and effective QEMU command; qm showcmd may activate storage.' >&2
exec /usr/bin/python3 -I /usr/local/sbin/gen-vm-args.py --vmid "$1" \
    --verify-bundle "/etc/proxmox-gpu-p2p/$1" --check-vm --check-effective-command
