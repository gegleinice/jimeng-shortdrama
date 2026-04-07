#!/usr/bin/env bash
# 示例：基于关键帧 + 多参考跑一段 multimodal2video（请按需改路径与 prompt）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DREAMINA="${DREAMINA:-$HOME/.local/bin/dreamina}"

SHOT="D08"
KEYFRAME="$ROOT/exports/keyframes/${SHOT}.png" # 需先用 image2image/text2image 生成

# ref_bundle 来自 storyboard/shots.csv，此处示例为悟空质问镜
"$DREAMINA" multimodal2video \
  --image "$ROOT/refs/wukong/front.png" \
  --image "$ROOT/refs/wukong/three_quarter.png" \
  --image "$KEYFRAME" \
  --ratio 16:9 \
  --duration 5 \
  --video_resolution 720p \
  --model_version seedance2.0fast \
  --prompt "Cinematic drama, Sun Wukong right eye blindfold strap left dim eye, aggressive snarl, slight handheld camera, same monk robes as reference, interior banquet courtyard background soft bokeh warm lantern key from upper left, no subtitles, no Chinese text in frame" \
  --poll 0

echo "使用返回的 submit_id 执行: dreamina query_result --submit_id=..."
