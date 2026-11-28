#!/usr/bin/env bash
# Removes face-lock. Your enrolled face, settings and logs stay unless you pass --purge.
set -euo pipefail

DATA="${XDG_DATA_HOME:-$HOME/.local/share}/face-lock"
UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/face-lock.service"

systemctl --user disable --now face-lock.service 2>/dev/null || true
rm -f "$UNIT" "$HOME/.local/bin/face-lock"
systemctl --user daemon-reload
rm -rf "$DATA/app"

if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$DATA" "${XDG_CONFIG_HOME:-$HOME/.config}/face-lock" "${XDG_STATE_HOME:-$HOME/.local/state}/face-lock"
  echo "face-lock removed, with your enrolled face, settings and logs."
else
  echo "face-lock removed. Your enrolled face is kept in $DATA; use --purge to delete it."
fi
