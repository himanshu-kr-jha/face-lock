#!/usr/bin/env bash
# Installs face-lock for the current user: no sudo, nothing outside your home folder.
# The watcher service is installed but only started once you have enrolled your face.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="${XDG_DATA_HOME:-$HOME/.local/share}/face-lock/app"
BIN="$HOME/.local/bin"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

declare -A MODELS=(
  [face_detection_yunet_2023mar.onnx]="face_detection_yunet/face_detection_yunet_2023mar.onnx 8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
  [face_recognition_sface_2021dec.onnx]="face_recognition_sface/face_recognition_sface_2021dec.onnx 0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
)

mkdir -p "$APP/models" "$BIN" "$UNIT_DIR"
chmod 700 "$(dirname "$APP")"

for name in "${!MODELS[@]}"; do
  read -r path sha <<<"${MODELS[$name]}"
  dest="$APP/models/$name"
  if [[ -f "$SRC/models/$name" ]] && echo "$sha  $SRC/models/$name" | sha256sum -c --quiet 2>/dev/null; then
    cp "$SRC/models/$name" "$dest"
  elif ! { [[ -f "$dest" ]] && echo "$sha  $dest" | sha256sum -c --quiet 2>/dev/null; }; then
    echo "Downloading $name"
    curl -fsSL --max-time 300 -o "$dest.part" "https://github.com/opencv/opencv_zoo/raw/main/models/$path"
    echo "$sha  $dest.part" | sha256sum -c --quiet || { rm -f "$dest.part"; echo "Checksum mismatch for $name"; exit 1; }
    mv "$dest.part" "$dest"
  fi
done

if [[ ! -x "$APP/.venv/bin/python" ]]; then
  if command -v uv >/dev/null; then
    uv venv -q --python /usr/bin/python3 "$APP/.venv"
  else
    python3 -m venv "$APP/.venv"
  fi
fi
if command -v uv >/dev/null; then
  uv pip install -q --python "$APP/.venv/bin/python" -r "$SRC/requirements.txt"
else
  "$APP/.venv/bin/pip" install -q -r "$SRC/requirements.txt"
fi

install -m 644 "$SRC/face_lock.py" "$SRC/facelock_core.py" "$APP/"
cat > "$BIN/face-lock" <<EOF
#!/bin/sh
exec "$APP/.venv/bin/python" -I "$APP/face_lock.py" "\$@"
EOF
chmod 755 "$BIN/face-lock"

cat > "$UNIT_DIR/face-lock.service" <<EOF
[Unit]
Description=face-lock: lock the screen when someone else is at the laptop
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=$BIN/face-lock run
Restart=on-failure
RestartSec=10
Nice=10

[Install]
WantedBy=graphical-session.target
EOF
systemctl --user daemon-reload

if [[ -f "${XDG_DATA_HOME:-$HOME/.local/share}/face-lock/owner.npz" ]]; then
  systemctl --user enable --now face-lock.service
  systemctl --user restart face-lock.service
  echo "Installed and running."
else
  echo "Installed. Next steps:"
  echo "  1. face-lock enroll                        (sit alone in front of the laptop)"
  echo "  2. face-lock test                          (check it recognises you)"
  echo "  3. systemctl --user enable --now face-lock (start watching, and at every login)"
fi
