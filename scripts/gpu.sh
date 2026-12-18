#!/usr/bin/env bash
# Free the GPU for something else (games) and give it back to the agents.
#
#   scripts/gpu.sh pause    stop the agent worker at once, unload every model
#   scripts/gpu.sh resume   start the worker; a cut-off job resumes from its
#                           step journal (it does not start over)
#   scripts/gpu.sh status   worker state, queue, loaded models, GPU memory
#
# From Windows: wsl.exe -e bash -lc "~/workspace/makerops/makerops-ai/scripts/gpu.sh pause"
#
# A pause cuts the running job off mid-step (even mid model call). The worker
# re-queues it on the next start, telling it the steps it already took;
# repeated writes are deduplicated by mcp-tools. Pauses never count against
# SMOLAGENTS_RESTART_RESUMES. New jobs dispatched while paused just wait.
# Open WebUI chats still load models on demand — don't chat while gaming.
set -euo pipefail

LLAMACPP=${LLAMACPP_URL:-http://localhost:8110}
MARKER=/data/jobs/PAUSE_REQUESTED   # smolagents' JOBS_DIR inside its container

running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }

gpu_mem() {
  command -v nvidia-smi >/dev/null &&
    nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader |
    sed 's/^/GPU memory used: /' || true
}

loaded_router_models() {
  curl -s --max-time 5 "$LLAMACPP/v1/models" | python3 -c '
import json, sys
try:
    for m in json.load(sys.stdin)["data"]:
        if (m.get("status") or {}).get("value") not in ("unloaded", None):
            print(m["id"])
except Exception:
    pass'
}

loaded_ollama_models() {
  running ollama && docker exec ollama ollama ps 2>/dev/null | awk 'NR>1 && $1 {print $1}' || true
}

pause() {
  if running smolagents; then
    docker exec smolagents sh -c "mkdir -p /data/jobs && touch $MARKER"
    docker stop -t 10 smolagents >/dev/null
    echo "Agent worker stopped (a running job resumes on 'resume')."
  else
    echo "Agent worker already stopped."
  fi
  for m in $(loaded_router_models); do
    curl -s --max-time 30 -X POST "$LLAMACPP/models/unload" \
      -H 'Content-Type: application/json' -d "{\"model\":\"$m\"}" >/dev/null &&
      echo "Unloaded $m (llama.cpp)." || echo "Could not unload $m (llama.cpp)."
  done
  for m in $(loaded_ollama_models); do
    docker exec ollama ollama stop "$m" >/dev/null && echo "Unloaded $m (Ollama)." ||
      echo "Could not unload $m (Ollama)."
  done
  if running trellis; then docker stop trellis >/dev/null && echo "Stopped trellis."; fi
  sleep 3
  gpu_mem
}

resume() {
  if running smolagents; then
    echo "Agent worker already running."
  else
    docker start smolagents >/dev/null
    echo "Agent worker started; models load on the next job."
  fi
}

status() {
  if running smolagents; then echo "Agent worker: running"; else echo "Agent worker: stopped (paused)"; fi
  curl -s --max-time 5 localhost:8099/healthz | python3 -c '
import json, sys
try:
    print("Jobs:", json.load(sys.stdin).get("jobs"))
except Exception:
    print("Jobs: mcp-tools unreachable")'
  echo "Loaded (llama.cpp): $(loaded_router_models | tr '\n' ' ')"
  echo "Loaded (Ollama): $(loaded_ollama_models | tr '\n' ' ')"
  gpu_mem
}

case "${1:-status}" in
  pause) pause ;;
  resume) resume ;;
  status) status ;;
  *) echo "usage: $0 pause|resume|status" >&2; exit 2 ;;
esac
