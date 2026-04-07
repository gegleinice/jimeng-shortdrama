# 全局风格配方（Style Recipe）

> **本文件是所有 prompt 的视觉风格真值。** 任何图/视频生成的 prompt 都必须以本文件的 `STYLE_RECIPE` 开头。禁止任何人随意改写其中词汇。

---

## 1. 风格定位

**写实向中国动画电影**——介于《雾山五行》的粗犷水墨动作与《哪吒之魔童降世》的精致 3D 之间，偏向后者的渲染精度但保留手绘描边质感。

---

## 2. 风格配方（STYLE_RECIPE — 可复制段）

```
thick black ink outlines 3px weight,
flat cel-shaded coloring with 3 tone levels per surface: deep shadow, mid-tone, specular highlight,
muted earth-tone palette limited to: ochre #C4955A, indigo #2C3E6B, vermillion #B33A2A, ink-black #1A1A1A, parchment-cream #F2E8D5, dusty teal #5B8A8A,
subtle paper grain texture overlay on all surfaces,
volumetric dusk lighting with warm amber key light from upper-left 45 degrees and cool blue-gray fill from lower-right,
characters have angular jaw lines, narrow almond-shaped eyes, exaggerated brow ridges, stylized non-realistic proportions,
non-photorealistic animated faces, no real human skin texture,
cinematic 2.39:1 film framing aesthetic,
```

---

## 3. 各元素约束详解

### 3.1 描边
- 所有角色和前景物体：**黑色描边，视觉等效 3px**（角色轮廓线粗，内部结构线细 1.5px）
- 远景建筑：描边减半或省略（空气透视）

### 3.2 色调分层
- 每个表面严格 **3 级**：暗部 / 中间调 / 高光，过渡不要平滑渐变（保持色块感）
- 阴影色调偏冷（加入 indigo），高光色调偏暖（加入 ochre）

### 3.3 调色板
| 角色    | 主色                  | 副色                  |
|---------|----------------------|----------------------|
| 唐僧    | ochre #C4955A        | parchment #F2E8D5    |
| 悟空    | ink-black #1A1A1A    | dusty-gold #B8963E   |
| 八戒    | vermillion #B33A2A   | ochre #C4955A        |
| 灵吉    | indigo #2C3E6B       | dusty teal #5B8A8A   |
| 环境    | blue-gray #6B7B8D    | amber #D4A857        |

### 3.4 光线
- **主光**：画面左上 45° 暖琥珀色（色温 ~3200K），模拟灯笼/篝火
- **填充光**：右下冷蓝灰（色温 ~7500K），强度为主光的 30%
- **轮廓光**：极细暖边光（rim light），仅角色边缘，突出描边
- **全片统一**：不允许顶光、底光、正面平光

### 3.5 材质
- 所有表面叠加一层 **细密纸纹（paper grain / parchment texture）**，透明度 8-12%
- 织物有清晰的褶皱纹理但不是照片级——保持手绘感
- 金属（金箍棒、九齿钉耙）有 **氧化暗金属质感**，无镜面反射

### 3.6 角色面部造型比例
- 方下巴线条，窄杏仁眼，眉骨突出
- 嘴巴偏小，鼻梁有明确转折线
- 不要日式大眼、不要圆脸萌系、不要写实毛孔皮肤

---

## 4. 禁止项

- `photorealistic` / `hyperrealistic` / `real skin` / `real human`
- 日式赛璐璐大眼风格
- 水墨留白极简（需足够细节支撑叙事）
- 3D 游戏截图感 / Unreal Engine 渲染风
- 霓虹色 / 荧光色 / 高饱和流行色
- 任何与上述调色板冲突的颜色
