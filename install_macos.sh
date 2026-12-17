#!/usr/bin/env bash
# Silent macOS installer for Muse Discord Rich Presence.
# Installs pypresence & psutil, writes ~/.muse-rpc.json, generates and loads
# ~/Library/LaunchAgents/com.muse-discord-rpc.plist automatically (no manual
# plist editing required).
#
# Usage:
#   ./install_macos.sh [DISCORD_APPLICATION_ID]
#   ./install_macos.sh --uninstall
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST_DST="$HOME/Library/LaunchAgents/com.muse-discord-rpc.plist"
OLD_ACTIVITY_PLIST="$HOME/Library/LaunchAgents/com.muse-activity.plist"
CONFIG_PATH="$HOME/.muse-rpc.json"
LOG_PATH="$HOME/muse-discord-rpc/rpc.log"

unload_existing_plists() {
  for p in "$HOME/Library/LaunchAgents"/*.plist; do
    [[ -f "$p" ]] || continue
    if grep -qE "muse_rpc\.py|muse_activity\.py" "$p" 2>/dev/null; then
      launchctl unload -w "$p" 2>/dev/null || launchctl unload "$p" 2>/dev/null || true
    fi
  done
}

if [[ "${1:-}" == "--uninstall" ]]; then
  unload_existing_plists
  launchctl unload "$PLIST_DST" 2>/dev/null || true
  launchctl unload "$OLD_ACTIVITY_PLIST" 2>/dev/null || true
  rm -f "$PLIST_DST"
  pkill -f "muse_rpc\.py" 2>/dev/null || true
  pkill -f "muse_activity\.py" 2>/dev/null || true
  echo "Uninstalled Muse Discord RPC LaunchAgent and stopped running process."
  exit 0
fi

# Prefer Homebrew / real Python 3 over Apple shim when available
PYTHON_BIN="$(command -v python3 || true)"
for cand in /opt/homebrew/bin/python3 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /usr/local/bin/python3 /usr/bin/python3; do
  if [[ -x "$cand" ]]; then
    PYTHON_BIN="$cand"
    break
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  echo "ERROR: python3 not found. Install Python 3.9+ first (e.g. brew install python)." >&2
  exit 1
fi

echo "Installing Python dependencies (pypresence, psutil)..."
"$PYTHON_BIN" -m pip install --quiet --upgrade pypresence psutil 2>/dev/null \
  || "$PYTHON_BIN" -m pip install --quiet --user --break-system-packages --upgrade pypresence psutil

CLIENT_ID="${1:-${DISCORD_MUSE_CLIENT_ID:-}}"
if [[ -n "$CLIENT_ID" && "$CLIENT_ID" != "YOUR_APPLICATION_ID_HERE" ]]; then
  "$PYTHON_BIN" - "$CONFIG_PATH" "$CLIENT_ID" <<'PY'
import json, pathlib, sys
cfg_path = pathlib.Path(sys.argv[1])
client_id = sys.argv[2]
data = {}
if cfg_path.is_file():
    try:
        parsed = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if isinstance(parsed, dict):
            data = parsed
    except Exception:
        pass
data["client_id"] = client_id
cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"Saved custom client_id to {cfg_path}")
PY
else
  echo "Using built-in 'Muse AI' Discord Application ID (no Developer Portal setup needed)."
fi

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/muse-discord-rpc"

# Stop any previous Muse RPC / activity LaunchAgents so duplicate daemons never fight
unload_existing_plists
launchctl unload "$OLD_ACTIVITY_PLIST" 2>/dev/null || true
launchctl unload "$PLIST_DST" 2>/dev/null || true
pkill -f "muse_rpc\.py" 2>/dev/null || true

cat > "$PLIST_DST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>com.muse.rpc</string>
	<key>ProgramArguments</key>
	<array>
		<string>${PYTHON_BIN}</string>
		<string>-u</string>
		<string>${REPO_DIR}/muse_rpc.py</string>
	</array>
	<key>WorkingDirectory</key>
	<string>${REPO_DIR}</string>
	<key>RunAtLoad</key>
	<true/>
	<key>KeepAlive</key>
	<true/>
	<key>StandardOutPath</key>
	<string>${LOG_PATH}</string>
	<key>StandardErrorPath</key>
	<string>${LOG_PATH}</string>
</dict>
</plist>
PLIST

launchctl load "$PLIST_DST"
echo "Installed and started LaunchAgent ($PLIST_DST) using $PYTHON_BIN"
echo "Logs: $LOG_PATH"
