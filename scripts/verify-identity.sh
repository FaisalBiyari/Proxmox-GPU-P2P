#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Run INSIDE the guest. No legacy address-only success path.
set -eu
here="$(cd -- "$(dirname -- "$0")" && pwd -P)"
exec /usr/bin/python3 -I "$here/verify-identity.py" "$@"
