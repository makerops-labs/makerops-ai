#!/bin/bash
# Tears down the Phoenix stack completely.
# Removes containers, images, and networks created by this service.
#
# WARNING: with --data it also deletes ./data (the SQLite trace database).
# Without it, trace history and the admin account are kept.
set -e

PROJECT=phoenix
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

WIPE_DATA=0
[[ "${1:-}" == "--data" ]] && WIPE_DATA=1

CONTAINERS=$(docker compose -p "$PROJECT" ps -a \
    --format "  {{.Name}}  ({{.Status}})" 2>/dev/null || true)
IMAGES=$(docker compose -p "$PROJECT" images 2>/dev/null \
    | awk 'NR>1 && $2!="<none>" {print "  "$2":"$3}' | sort -u || true)
NETWORKS=$(docker network ls \
    --filter "label=com.docker.compose.project=$PROJECT" \
    --format "  {{.Name}}" 2>/dev/null || true)

echo "══════════════════════════════════════════"
echo "  phoenix — teardown"
echo "══════════════════════════════════════════"
echo ""
echo "The following will be permanently removed:"
echo ""
echo "Containers:"
[[ -n "$CONTAINERS" ]] && echo "$CONTAINERS" || echo "  (none)"
echo ""
echo "Images:"
[[ -n "$IMAGES" ]] && echo "$IMAGES" || echo "  (none)"
echo ""
echo "Networks:"
[[ -n "$NETWORKS" ]] && echo "$NETWORKS" || echo "  (none)"
echo ""
if [[ $WIPE_DATA -eq 1 ]]; then
    echo "Data (--data): ./data — ALL traces, users and API keys (SQLite DB)"
else
    echo "Data: ./data is KEPT (re-run with --data to delete traces and accounts)"
fi
echo ""
echo "──────────────────────────────────────────"
echo ""
read -r -p "Proceed with teardown? [y/N] " REPLY
echo ""

if [[ ! "$REPLY" =~ ^[Yy]$ ]]; then
    echo "Aborted — nothing was removed."
    exit 0
fi

echo "Removing containers, images, and networks..."
docker compose -p "$PROJECT" down --volumes --rmi all --remove-orphans

if [[ $WIPE_DATA -eq 1 ]]; then
    echo "Deleting ./data ..."
    rm -rf ./data
fi

echo ""
echo "Done. Re-run start.sh to create a fresh installation."
echo "Note: if ./data was deleted, PHOENIX_INGEST_KEY in .env is stale — clear it (set empty) before start.sh."
