#!/usr/bin/env bash
# Graceful pause of the agent worker, to free the GPU (games) — the same
# switch as the Pause page (mcp.localhost/pause, linked in the MCP Tools nav).
#
#   scripts/gpu.sh pause    request a pause and wait until the GPU is free
#                           (Ctrl-C stops waiting; the pause stays requested)
#   scripts/gpu.sh resume   clear it; the agent continues where it stopped
#   scripts/gpu.sh status   pause state, queue, GPU memory
#
# From Windows: wsl.exe -e bash -lc "~/workspace/makerops/makerops-ai/scripts/gpu.sh pause"
#
# Pausing lets the current step (one model reply or tool call) finish; the
# worker then waits with the agent's memory intact and unloads every model.
# Resume continues as though nothing happened. See smolagents/agents/pause.py.
set -euo pipefail

JOBS=/data/jobs                       # smolagents' JOBS_DIR inside its container

running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
in_jobs() { docker exec smolagents sh -c "$1"; }
state() { in_jobs "cat $JOBS/pause_state.json 2>/dev/null" | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin).get("state", "unknown"))
except Exception:
    print("unknown")'; }
gpu_mem() {
  command -v nvidia-smi >/dev/null &&
    nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader |
    sed 's/^/GPU memory used: /' || true
}

running smolagents || { echo "The agent worker (smolagents) is not running."; exit 1; }

case "${1:-status}" in
  pause)
    in_jobs "touch $JOBS/PAUSED"
    echo "Pause requested; waiting for the current step to finish..."
    until [ "$(state)" = paused ]; do sleep 5; done
    echo "Paused — models unloaded."
    gpu_mem ;;
  resume)
    in_jobs "rm -f $JOBS/PAUSED"
    echo "Resumed; the agent continues where it stopped." ;;
  status)
    if in_jobs "test -e $JOBS/PAUSED"; then
      [ "$(state)" = paused ] && echo "Paused — GPU free" || echo "Pausing (current step finishing)"
    else
      echo "Running"
    fi
    curl -s --max-time 5 localhost:8099/healthz | python3 -c '
import json, sys
try:
    print("Jobs:", json.load(sys.stdin).get("jobs"))
except Exception:
    print("Jobs: mcp-tools unreachable")'
    gpu_mem ;;
  *) echo "usage: $0 pause|resume|status" >&2; exit 2 ;;
esac
