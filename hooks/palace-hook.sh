#!/bin/sh
# MemoryPalace hook for Claude Code. No Python on this path. Never blocks the harness: always exits 0 (INV-13).
# usage: palace-hook.sh <EventName>   (hook JSON arrives on stdin)
EVENT="${1:-Unknown}"
SOCK="${PALACE_SOCK:-$HOME/.palace/run/palace.sock}"
SPOOL="${PALACE_SPOOL:-$HOME/.palace/spool/claude-code.jsonl}"
PAYLOAD=$(cat | tr -d '\n')
[ -z "$PAYLOAD" ] && exit 0
WAIT=0.2; [ "$EVENT" = "SessionStart" ] && WAIT=2   # only the first hook waits for an answer: the brief
OUT=$(printf '%s' "$PAYLOAD" | curl -sf --unix-socket "$SOCK" --connect-timeout 0.1 --max-time "$WAIT" \
  -H 'Content-Type: application/json' -H 'X-Palace-Agent: observer' -H 'X-Palace-Brief-As: claude-code-hook' \
  --data-binary @- "http://palace/v1/hook/claude-code" 2>/dev/null)
RC=$?
if [ $RC -ne 0 ]; then  # daemon down, slow or refusing: spool locally; the sync script or `palace observe` replays it later
  mkdir -p "$(dirname "$SPOOL")" 2>/dev/null
  printf '%s\n' "$PAYLOAD" >> "$SPOOL" 2>/dev/null
  exit 0
fi
[ "$EVENT" = "SessionStart" ] && printf '%s\n' "$OUT"   # stdout of SessionStart is added to the session context
exit 0
