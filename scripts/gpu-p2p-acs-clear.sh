#!/usr/bin/env bash
# gpu-p2p-acs-clear.sh — systemd entrypoint name; real logic is acs-clear.sh.
# Install BOTH to /usr/local/sbin/ (this file just forwards). MIT licensed.
exec /usr/local/sbin/acs-clear.sh --from-conf
