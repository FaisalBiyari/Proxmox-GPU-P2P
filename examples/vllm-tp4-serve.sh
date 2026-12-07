#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Foreground TP4 launcher. Only activate a reviewed, trusted ROCm venv.
set -eo pipefail
set +x
umask 077
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ $# -eq 1 && $1 == --help ]]; then
    printf '%s\n' 'Usage: bash examples/vllm-tp4-serve.sh --venv /absolute/venv --model /absolute/model --api-key-file /absolute/private/key [options]'
    exec /usr/bin/python3 -I "$here/vllm-tp4-serve.py" --help
fi
if [[ $# -lt 2 || $1 != --venv || $2 != /* ]]; then
    echo 'vllm-tp4: specify --venv /absolute/venv first' >&2
    exit 2
fi
if [[ $EUID == 0 ]]; then
    echo 'vllm-tp4: refuse root; use a dedicated unprivileged guest user' >&2
    exit 1
fi
venv="$(realpath -e -- "$2")"
shift 2
if [[ ! -f "$venv/pyvenv.cfg" || ! -r "$venv/bin/activate" || ! -x "$venv/bin/python" ]]; then
    echo 'vllm-tp4: incomplete virtual environment' >&2
    exit 1
fi
# Preserve reviewed activation-time ROCm library paths and tuning.
# Do not use system vLLM if activation or the selected venv fails.
source "$venv/bin/activate"
set -euo pipefail
set +x
unset PYTHONHOME PYTHONPATH VLLM_API_KEY
exec "$venv/bin/python" -I "$here/vllm-tp4-serve.py" "$@"
