#!/bin/sh
# Start the MemoryPalace daemon in the foreground (the background service runs this).
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DATA=${PALACE_HOME:-$HOME/.palace}
mkdir -p "$DATA/run"
# optional local-model settings, see ops/model.env.example
if [ -f "$DATA/secrets/model.env" ]; then set -a; . "$DATA/secrets/model.env"; set +a; fi
exec "$ROOT/.venv/bin/palace" serve --home "$DATA" --sock "$DATA/run/palace.sock" --port "${PALACE_PORT:-7710}"
