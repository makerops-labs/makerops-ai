#!/bin/bash
# Starts the Phoenix trace viewer / OTLP collector.
# Auto-generates secrets on first run and mints an ingest key
# (PHOENIX_INGEST_KEY) for smolagents.
set -e

PROJECT=phoenix

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── First-run: create .env from template ──────────────────────────────────────
if [[ ! -f .env ]]; then
    echo "Creating .env from .env.example..."
    cp .env.example .env
fi

# ── Secret generation ─────────────────────────────────────────────────────────
generate_if_needed() {
    local var="$1"
    local len="${2:-32}"
    local prefix="${3:-}"
    if grep -q "^${var}=GENERATE_ME" .env 2>/dev/null; then
        local val
        val="${prefix}$(openssl rand -hex "$len")"
        sed -i "s|^${var}=GENERATE_ME|${var}=${val}|" .env
        echo "  Generated ${var}." >&2
    fi
}

# Variables added to .env.example after a .env was created are appended as
# GENERATE_ME so the generator below fills them in.
for var in PHOENIX_SECRET PHOENIX_ADMIN_SECRET PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD; do
    grep -q "^${var}=" .env || printf '\n%s=GENERATE_ME\n' "$var" >> .env
done
grep -q "^PHOENIX_INGEST_KEY=" .env || printf '\nPHOENIX_INGEST_KEY=\n' >> .env

generate_if_needed PHOENIX_SECRET 32
# Admin secret must contain a digit and a lowercase letter: "a1" prefix guarantees both.
generate_if_needed PHOENIX_ADMIN_SECRET 32 a1
generate_if_needed PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD 16

# ── Data dir (created as the invoking user; container runs as this uid) ───────
mkdir -p data
export PHOENIX_UID="${PHOENIX_UID:-$(id -u)}"
export PHOENIX_GID="${PHOENIX_GID:-$(id -g)}"

# ── Pull and start ─────────────────────────────────────────────────────────────
echo "Pulling pinned image..."
docker compose -p "$PROJECT" pull

echo "Starting services..."
docker compose -p "$PROJECT" up -d

PHOENIX_PORT=$(grep "^PHOENIX_PORT_HOST=" .env | cut -d= -f2-)
PHOENIX_PORT=${PHOENIX_PORT:-6006}

echo "Waiting for Phoenix (up to 60s)..."
ready=0
for _ in $(seq 1 30); do
    if curl -fsS -o /dev/null "http://localhost:${PHOENIX_PORT}/healthz" 2>/dev/null; then
        ready=1
        break
    fi
    sleep 2
done
if [[ $ready -ne 1 ]]; then
    echo "ERROR: Phoenix did not become healthy. Check: docker compose -p $PROJECT logs phoenix" >&2
    exit 1
fi

# ── Mint the ingest key (system key; admin secret is only used here) ──────────
if [[ -z "$(grep "^PHOENIX_INGEST_KEY=" .env | cut -d= -f2-)" ]]; then
    echo "Minting ingest key..."
    ADMIN_SECRET=$(grep "^PHOENIX_ADMIN_SECRET=" .env | cut -d= -f2-)
    RESP=$(curl -sS -w '\n%{http_code}' -X POST "http://localhost:${PHOENIX_PORT}/v1/system/api_keys" \
        -H "Authorization: Bearer ${ADMIN_SECRET}" \
        -H "Content-Type: application/json" \
        -d '{"data":{"name":"smolagents-ingest","description":"OTLP trace ingestion for smolagents"}}') || {
        echo "ERROR: request to mint the ingest key failed." >&2
        exit 1
    }
    CODE=$(printf '%s' "$RESP" | tail -n1)
    BODY=$(printf '%s' "$RESP" | sed '$d')
    if [[ "$CODE" != 2* ]]; then
        echo "ERROR: ingest key request returned HTTP ${CODE} (response body withheld)." >&2
        exit 1
    fi
    KEY=$(printf '%s' "$BODY" | python3 -c '
import json, sys
d = json.load(sys.stdin)
k = (d.get("data") or {}).get("key") or d.get("key")
if not k:
    sys.exit(1)
print(k)
') || {
        echo "ERROR: could not find a key in the Phoenix response." >&2
        exit 1
    }
    sed -i "s|^PHOENIX_INGEST_KEY=.*|PHOENIX_INGEST_KEY=${KEY}|" .env
    echo "  Ingest key written to .env (PHOENIX_INGEST_KEY)."
fi

echo ""
echo "Phoenix is ready."
echo ""
echo "  UI:    http://localhost:${PHOENIX_PORT}  (or http://phoenix.localhost via name-proxy)"
echo "  Login: admin@localhost, password = PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD in .env"
echo "  OTLP:  http://localhost:${PHOENIX_PORT}/v1/traces"
echo ""
echo "smolagents picks up the ingest key on its next start.sh."
echo "To watch logs: docker compose -p $PROJECT logs -f phoenix"
