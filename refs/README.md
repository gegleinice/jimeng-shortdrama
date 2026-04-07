# 参考图包

- **生成清单**：见 [PROMPTS.csv](PROMPTS.csv)（与圣经 [../bible/characters.md](../bible/characters.md) 对齐）。
- **重新生成全部**：在项目根执行  
  `python3 scripts/generate_refs_from_csv.py`  
  已存在且大于 5KB 的 PNG 会跳过。
- **目录约定**
  - `tangseng/`：`front` `three_quarter` `side` `full_body`
  - `wukong/`：同上（悟空右眼蒙布+左灰金眼为硬约束）
  - `bajie/`、`lingji/`：同上
  - `gaolaozhuang/`：`establishing_wide` `angle_east` `gate_south`

后续分镜表里 **ref_bundle** 列引用上述相对路径，图生视频时用 `dreamina multimodal2video --image` 多次传入同 bundle。
