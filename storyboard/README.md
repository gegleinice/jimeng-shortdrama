# 分镜表

- 主表：[shots.csv](shots.csv)（UTF-8）。
- **列说明**
  - `scene`：A/B/C/D 四场，与 [../bible/locations.md](../bible/locations.md) 对齐。
  - `ref_bundle`：分号分隔的参考图路径（相对项目根），供 `multimodal2video` / `image2image` 使用。
  - `risk`：low / med / high，对应 [../bible/characters.md](../bible/characters.md) 一致性策略。
- **与音轨对齐**：每镜 `duration_sec` 为初估值；定稿应以 [../audio/bed.csv](../audio/bed.csv) 累计时长调整。
