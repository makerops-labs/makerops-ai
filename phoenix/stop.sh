#!/bin/bash
# Stops the Phoenix container. Trace data in ./data is preserved.
set -e

PROJECT=phoenix
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

docker compose -p "$PROJECT" down "$@"
