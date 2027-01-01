#!/usr/bin/env bash
# One-time setup. Registers Japam's helper with Chrome (native messaging): Chrome starts the speech
# server only while the extension uses it, and it stops 3 minutes after you're done, when you disable
# the extension, or when Chrome closes. Nothing runs or listens in the background otherwise.
#   ./install.sh               install / update
#   ./install.sh --uninstall   remove the helper registration
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
NAME=com.japam.server
HOST_DIRS=("$HOME/.config/google-chrome/NativeMessagingHosts")
for d in chromium google-chrome-beta google-chrome-unstable BraveSoftware/Brave-Browser; do
  [ -d "$HOME/.config/$d" ] && HOST_DIRS+=("$HOME/.config/$d/NativeMessagingHosts")
done

# Older versions installed an always-listening systemd socket: remove it.
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
if [ -e "$UNIT_DIR/japam.socket" ] || [ -e "$UNIT_DIR/japam.service" ]; then
  systemctl --user disable --now japam.socket japam.service 2>/dev/null || true
  rm -f "$UNIT_DIR/japam.socket" "$UNIT_DIR/japam.service"
  systemctl --user daemon-reload 2>/dev/null || true
  echo "[japam] removed the old always-on systemd socket"
fi

if [ "${1:-}" = "--uninstall" ]; then
  for d in "${HOST_DIRS[@]}"; do rm -f "$d/$NAME.json"; done
  echo "[japam] helper unregistered. Run ./start.sh by hand if you want to use Japam without it."
  exit 0
fi

"$DIR/start.sh" --setup

# Chrome gives an unpacked extension an ID derived from its folder path.
EXT_ID=$(python3 -c "import hashlib,sys;h=hashlib.sha256(sys.argv[1].encode()).hexdigest()[:32];print(''.join(chr(97+int(c,16)) for c in h))" "$DIR/extension")
for d in "${HOST_DIRS[@]}"; do
  mkdir -p "$d"
  cat > "$d/$NAME.json" <<JSON
{
  "name": "$NAME",
  "description": "Japam speech server (started by the Japam extension only while in use)",
  "path": "$DIR/server/japam-host.sh",
  "type": "stdio",
  "allowed_origins": ["chrome-extension://$EXT_ID/"]
}
JSON
done
echo
echo "[japam] Installed. Only the Japam extension ($EXT_ID) may start the helper."
echo "        The server runs only while you use Japam; logs: server/data/server.log"
echo "        Reload the extension in chrome://extensions to pick this up."
echo "        Remove: ./install.sh --uninstall"
