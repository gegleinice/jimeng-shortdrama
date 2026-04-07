#!/usr/bin/env bash
# 轮询第一、二幕任务并在成功后下载 MP4（第三幕已完成见 opening-act3-finale.mp4）
set -euo pipefail
DREAMINA="${DREAMINA:-$HOME/.local/bin/dreamina}"
DIR="$(cd "$(dirname "$0")" && pwd)"
ACT1_ID="d51072ba8783722c"
ACT2_ID="8fd92ab592f9494b"

extract_url() {
  "$DREAMINA" query_result --submit_id="$1" 2>&1 | python3 -c '
import sys, json
j=json.load(sys.stdin)
if j.get("gen_status")!="success":
    sys.exit(1)
v=j.get("result_json",{}).get("videos") or []
print(v[0]["video_url"] if v else "", end="")
' 2>/dev/null || true
}

poll_one() {
  local id="$1" out="$2"
  [[ -s "$out" ]] && return 0
  local url
  url="$(extract_url "$id")"
  if [[ -n "$url" ]]; then
    echo "Downloading $id -> $out"
    curl -fsSL -o "$out" "$url"
    return 0
  fi
  return 1
}

echo "按 Ctrl+C 停止。任务在队列中时请耐心等待。"
while [[ ! -s "$DIR/opening-act1-emerge.mp4" ]] || [[ ! -s "$DIR/opening-act2-orbit.mp4" ]]; do
  poll_one "$ACT1_ID" "$DIR/opening-act1-emerge.mp4" || true
  poll_one "$ACT2_ID" "$DIR/opening-act2-orbit.mp4" || true
  if [[ -s "$DIR/opening-act1-emerge.mp4" ]] && [[ -s "$DIR/opening-act2-orbit.mp4" ]]; then
    echo "两幕均已下载完成。"
    break
  fi
  sleep 45
done
