#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Opt-in BAR recovery; never source the configuration as shell code.
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
exec /usr/bin/python3 -I /usr/local/sbin/gpu-p2p-bars-rescan.py "$@"
