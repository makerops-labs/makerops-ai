#!/usr/bin/env bash
# Install/refresh the practice-scan systemd user units (idempotent).
# The units assume this checkout lives at ~/workspace/makerops/makerops-ai.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
if [[ "$here" != "$HOME/workspace/makerops/makerops-ai/practice-scan" ]]; then
  echo "warning: units expect ~/workspace/makerops/makerops-ai/practice-scan, not $here" >&2
fi
dest="$HOME/.config/systemd/user"
mkdir -p "$dest"
for unit in "$here"/systemd/*; do
  ln -sfn "$unit" "$dest/$(basename "$unit")"
done
systemctl --user daemon-reload
systemctl --user enable --now practice-scan.timer
systemctl --user list-timers 'practice-scan*' --no-pager
