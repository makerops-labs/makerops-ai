#!/bin/bash
# Stops the text-to-speech container. Speech keeps no data on the host.
# --volumes is accepted for symmetry with other services (speech has none).
set -e

PROJECT=speech

docker compose -p "$PROJECT" down "$@"
