#!/usr/bin/env bash
# vllm-tp4-serve.sh — TEMPLATE showing the payoff stack on P2P GPUs (MIT).
# Replace the placeholders. The interesting bits for THIS repo:
#   * plain RCCL (NOT vLLM custom-AR / QuickReduce) if your virtual switch
#     model reports AtomicOpsCap Routing- (guest 'lspci -vv | grep AtomicOps'
#     decides): SM atomics to peer memory may not route through it. RCCL's
#     write+flag kernels ride the verified path at switch bandwidth.
#   * NCCL_P2P_DISABLE=0 + verify 'via P2P/IPC' in NCCL_DEBUG=INFO output.
#   * source your ROCm venv's activate script (LD_LIBRARY_PATH pinning).
set -u
VENV=/path/to/rocm-vllm-venv
MODEL=/path/to/model
TP=4
PORT=8000
LOG=$HOME/serve/serve.log
PID=$HOME/serve/vllm.pid
mkdir -p "$(dirname "$LOG")"
if [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2>/dev/null; then
  echo "already running: $(cat "$PID")"; exit 1; fi
: > "$LOG"
source "$VENV/bin/activate"
nohup setsid vllm serve "$MODEL" \
  --served-model-name p2p-model \
  --tensor-parallel-size "$TP" \
  --disable-custom-all-reduce \
  --dtype float16 --gpu-memory-utilization 0.90 \
  --max-model-len 131072 \
  --trust-remote-code \
  --host 0.0.0.0 --port "$PORT" \
  > "$LOG" 2>&1 < /dev/null &
echo $! > "$PID"
echo "PID $(cat $PID), log: $LOG    (stop: kill \$(cat $PID))"
# Validate the transport actually used (first request while NCCL_DEBUG=INFO):
#   grep 'via ' <<< "$(tail -500 $LOG)"   ->  want: via P2P/IPC
