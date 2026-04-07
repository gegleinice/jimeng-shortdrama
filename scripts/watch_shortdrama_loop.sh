#!/usr/bin/env bash
# macOS 无 GNU watch 时用本脚本循环监督（默认每 60 秒）
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
INTERVAL="${1:-60}"
echo "每 ${INTERVAL}s 刷新一次，Ctrl+C 结束"
while true; do
  "$DIR/watch_shortdrama.sh"
  echo ""
  sleep "$INTERVAL"
done
