#!/usr/bin/env bash
# 短剧渲染监督：进程 / 分镜数量 / 当前任务队列
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PID_FILE="$ROOT/exports/render.pid"
LOG="$ROOT/exports/render_log.txt"
STATE="$ROOT/exports/scenes/.render_state.json"
DREAMINA="${DREAMINA:-$HOME/.local/bin/dreamina}"

echo "=== $(date) ==="
if [[ -f "$PID_FILE" ]]; then
  pid="$(cat "$PID_FILE")"
  if ps -p "$pid" >/dev/null 2>&1; then
    echo "orchestrator: running pid=$pid $(ps -p "$pid" -o etime= 2>/dev/null | tr -d ' ')"
  else
    echo "orchestrator: NOT running (stale pid $pid)"
  fi
else
  echo "orchestrator: no pid file"
fi

n="$(ls "$ROOT"/exports/scenes/*.mp4 2>/dev/null | wc -l | tr -d ' ')"
echo "completed clips: $n / 21"
echo "--- last log ---"
tail -5 "$LOG" 2>/dev/null || true

if [[ -f "$STATE" ]]; then
  sid="$(python3 -c "import json;d=json.load(open('$STATE'));s=d.get('shots',{});a=None
for v in s.values():
  if v.get('submit_id') and not v.get('done_at'): a=v.get('submit_id')
print(a or '')" 2>/dev/null || true)"
  if [[ -n "${sid:-}" ]]; then
    echo "--- query active submit_id=$sid ---"
    "$DREAMINA" query_result --submit_id="$sid" 2>&1 | python3 -c "import sys,json; j=json.load(sys.stdin); q=j.get('queue_info') or {}; print('gen_status:', j.get('gen_status'), '| queue:', q.get('queue_status'), '| idx:', q.get('queue_idx'), '| len:', q.get('queue_length'))" 2>/dev/null || true
  fi
fi
