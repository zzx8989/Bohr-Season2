# `curve-digitizer` — 科研曲线图片数据恢复与可编辑矢量重绘

基于确定性计算机视觉流水线与纯 XML 矢量生成，从二维折线图或竖棒图（PNG/JPG）及配套 `meta.json` 中自动完成坐标标定、多系列分离、数据表恢复（`data.csv`）与原生可编辑矢量图重绘（`figure.svg`）。

## 目录结构

```text
.
├── SKILL.md          # Skill 入口规范与执行指南
├── SUBMISSION.md     # 参赛提交说明（好任务 / 好作品 / 好效果）
├── README.md         # 本使用说明
├── digitize.py       # 核心零重依赖运行时脚本（标准库 + Pillow + NumPy）
└── example/          # 最小合成示例（纯文本，无二进制图片）
    ├── README.md
    ├── meta.json
    ├── data.csv
    └── figure.svg
```

## 运行环境与依赖

- Python `3.10+`
- `Pillow`（`PIL`）
- `NumPy`（兼容 `1.2x` 与 `2.x`）

无需 `OpenCV`、`SciPy`、`Matplotlib` 或任何深度学习模型权重。

## 快速调用

```bash
python digitize.py <image_path> <meta.json> <output_dir>
```

输出文件（写入 `<output_dir>`）：
- `data.csv`：UTF-8，固定表头 `series,x,y`
- `figure.svg`：UTF-8 纯矢量可编辑 SVG（原生 `<text>`、真实矢量 `<polyline>`/`<line>`、无 `<image>`、扁平绝对坐标）
- `result.json`：标定结果与自检摘要（可选诊断记录）

## `meta.json` 输入格式

```json
{
  "x_ticks": [0, 40, 80, 120, 160],
  "y_ticks": [2.5, 3.0, 3.5, 4.0],
  "y_scale": "linear",
  "xlabel": "Specific capacity (mAh g⁻¹)",
  "ylabel": "Voltage (V)",
  "title": "Optional title",
  "series": [
    {"name": "0.1 C", "color": "#1f77b4", "kind": "line"},
    {"name": "1 C", "color": "#ff7f0e", "kind": "line"}
  ]
}
```

- `y_scale` 支持 `"linear"` 与 `"log"`。
- `y_ticks: []` 表示纵轴按坐标框高度比例（底 `0.0`、顶 `1.0`）标定，`figure.svg` 不输出纵轴数值刻度文本。
- `series[].kind` 支持 `"line"` 与 `"sticks"`。
- `series[].color` 支持 3/6/8 位 HEX、`rgb()` 及常见 CSS/`matplotlib` 命名色。

## 适用限制

- 仅适用于单个二维直角坐标系折线图/竖棒图；不支持自然照片、三维图、极坐标图、双 Y 轴或严重倾斜透视扫描图。
- 数据恢复为基于图片的视觉估读，不能替代丢失的原始实验记录。
