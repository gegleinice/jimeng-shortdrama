# 逐镜生产管线

## 顺序（每一镜）

1. **拼 prompt**：`bible/characters.md` 中出场角色 **整段复制锚点短语** + `bible/locations.md` 环境锚点（若院内景）+ `storyboard/shots.csv` 的 `action_summary`。
2. **关键帧**：优先 `dreamina image2image` 或 `text2image` 出 **首帧静图**，文件名 `exports/keyframes/{shot_id}.png`。
3. **图生视频**：`dreamina image2video` 或 `multimodal2video`（多参考更稳），时长对齐该镜 `duration_sec`（若模型仅支持 4–15s，拆成 A/B 两镜）。
4. **QC**：按 [QC_CHECKLIST.md](QC_CHECKLIST.md) 勾选；不通过则 **改首帧** 或降级为剪影镜（见 [../post/COMPOSITION_GUIDE.md](../post/COMPOSITION_GUIDE.md)）。
5. **落盘**：`exports/scenes/{scene}_{shot_id}.mp4`

## 自动调度（全部分镜 → 拼接成片）

在项目根执行：

```bash
python3 -u scripts/orchestrate_shortdrama.py 2>&1 | tee exports/render_log.txt
```

- 输出分镜：`exports/scenes/{scene}_{shot_id}.mp4`
- 状态断点：`exports/scenes/.render_state.json`（中断后重跑会先 **恢复未完成的 submit_id**）
- 成片（全部完成后）：`exports/final/shortdrama_autogen_16x9.mp4`

环境变量（可选）：`SHORTDRAMA_MAX_WAIT`、`SHORTDRAMA_POLL`、`SHORTDRAMA_MODEL`（`seedance2.0` / `seedance2.0fast`）。

## 示例命令

见 [dreamina_one_shot.example.sh](dreamina_one_shot.example.sh)（请复制后替换路径与 `submit_id` 查询）。

## 与 CSV 的映射

- `storyboard/shots.csv` → `ref_bundle` 拆成多条 `--image`。
- `audio/bed.csv` → 时间线上对齐 `primary_shots`。
