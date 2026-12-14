#!/bin/bash
# Starts the text-to-speech service (Kokoro).
set -e

PROJECT=speech

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── First-run: create .env from template ──────────────────────────────────────
if [[ ! -f .env ]]; then
    echo "Creating .env from .env.example..."
    cp .env.example .env
fi

# ── Pull and start ─────────────────────────────────────────────────────────────
echo "Pulling pinned image..."
docker compose -p "$PROJECT" pull

echo "Starting service..."
docker compose -p "$PROJECT" up -d

TTS_PORT=$(grep "^SPEECH_TTS_PORT_HOST=" .env | cut -d= -f2-)
TTS_PORT=${TTS_PORT:-8093}

echo ""
echo "Text-to-speech is starting."
echo ""
echo "  TTS: http://localhost:${TTS_PORT}/v1/audio/speech"
echo ""
echo "Optional Open WebUI wiring: Admin Settings → Audio (see README.md)."
echo "To watch startup: docker compose -p $PROJECT logs -f"
