#!/bin/sh
# Start MemoryPalace now and at every login (macOS). Stop and remove it with: sh ops/install-service.sh uninstall
# Optional overrides: PALACE_HOME (data folder), PALACE_PORT, PALACE_LABEL.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DATA=${PALACE_HOME:-$HOME/.palace}
PORT=${PALACE_PORT:-7710}
LABEL=${PALACE_LABEL:-com.palace.serve}
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

# stop a running copy and wait until it has really exited, so it releases the data folder
PID=$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk '$1=="pid"{print $3}')
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
while [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; do sleep 1; done
if [ "${1:-}" = uninstall ]; then
  rm -f "$PLIST"
  echo "Service removed. Your data is still in $DATA."
  exit 0
fi
[ -x "$ROOT/.venv/bin/palace" ] || { echo "First run: uv sync --frozen --no-dev (in $ROOT)" >&2; exit 1; }
[ -f "$DATA/vault/secrets/totp" ] || { echo "First run: .venv/bin/palace init" >&2; exit 1; }
mkdir -p "$DATA/log" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>$ROOT/ops/run-serve.sh</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>HOME</key><string>$HOME</string>
    <key>PALACE_HOME</key><string>$DATA</string>
    <key>PALACE_PORT</key><string>$PORT</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$DATA/log/serve.out</string>
  <key>StandardErrorPath</key><string>$DATA/log/serve.err</string>
</dict></plist>
PLIST_END
# launchd can need a moment after bootout before it accepts the job again
for _ in 1 2 3 4 5; do
  if launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null; then
    echo "MemoryPalace is running: http://127.0.0.1:$PORT"
    exit 0
  fi
  sleep 1
done
echo "Could not start the service. Run: launchctl bootstrap $DOMAIN $PLIST" >&2
exit 1
