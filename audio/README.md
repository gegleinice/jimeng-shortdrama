# 音轨时间轴（初稿）

- [bed.csv](bed.csv)：`est_sec` 按 **约每分钟 220–240 字** 旁白、对白略慢估算；**定稿**请以实际干音或 TTS 导出波形为准。
- `cumulative_end`：从开始到该行结束的累计秒数（约 **132s ≈ 2分12秒** 为本段剧本；全片若加前情与留白会更长）。
- `primary_shots`：建议承载该句台词的主分镜 ID，剪辑时拖入时间线对齐。

**工作流**

1. 用任意 TTS 或真人录制导出 `audio/dialogue.wav` / `audio/narration.wav`（分轨更佳）。
2. 在 DAW/剪映中量出每句 **真实 in/out**，回填新列 `actual_sec`（可自行扩展 CSV）。
3. 按真实时长缩放 [../storyboard/shots.csv](../storyboard/shots.csv) 中对应镜长，或插入 `INSERT` 缓冲镜。
