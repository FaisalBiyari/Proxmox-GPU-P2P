#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
exec /usr/bin/python3 -I /usr/local/sbin/gpu-p2p-acs.py "$@"
