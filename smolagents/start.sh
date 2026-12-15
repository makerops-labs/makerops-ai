#!/bin/bash
# Builds and starts the smolagents service.
# Requires ai/ollama to be running with the models in SMOLAGENTS_CODING_MODEL_ID
# and SMOLAGENTS_GENERAL_MODEL_ID pulled before agents can run.
set -e

PROJECT=smolagents

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── First-run: create .env from template ──────────────────────────────────────
if [[ ! -f .env ]]; then
    echo "Creating .env from .env.example..."
    cp .env.example .env
fi

# ── mcp-tools bearer token (MCPTOOLS_TOKEN in ../mcp-tools/.env) ──────────────
MCP_TOKEN=$(grep "^MCPTOOLS_TOKEN=" ../mcp-tools/.env 2>/dev/null | cut -d= -f2- || true)
if [[ -n "$MCP_TOKEN" && "$MCP_TOKEN" != "GENERATE_ME" ]]; then
    if grep -q "^SMOLAGENTS_MCP_TOKEN=" .env; then
        sed -i "s|^SMOLAGENTS_MCP_TOKEN=.*|SMOLAGENTS_MCP_TOKEN=${MCP_TOKEN}|" .env
    else
        printf '\nSMOLAGENTS_MCP_TOKEN=%s\n' "$MCP_TOKEN" >> .env
    fi
else
    echo "WARNING: no MCPTOOLS_TOKEN in ../mcp-tools/.env — run mcp-tools/start.sh" \
         "first, or agents get no MCP tools." >&2
fi

# ── Build and start ────────────────────────────────────────────────────────────
echo "Building image..."
docker compose -p "$PROJECT" build

echo "Starting services..."
docker compose -p "$PROJECT" up -d

SMOLAGENTS_PORT=$(grep "^SMOLAGENTS_PORT_HOST=" .env | cut -d= -f2-)
SMOLAGENTS_PORT=${SMOLAGENTS_PORT:-8090}

echo ""
echo "smolagents is starting. Ready in ~15 seconds."
echo ""
echo "  UI:    http://localhost:${SMOLAGENTS_PORT}"
echo ""
echo "Requires ai/llamacpp (general lead qwen4-35b-64k) and ai/ollama, with these pulled:"
echo "  qwen3.8:27b-64k                             # coding reviewer, debate-adjacent (docs/ai-setup-checklist.md)"
echo "  docker exec ollama ollama pull qwen3.5:9b    # vision, general reviewer"
echo ""
echo "To watch startup: docker compose -p $PROJECT logs -f smolagents"
