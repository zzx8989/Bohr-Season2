# 最小示例说明（合成示意案例）

本目录提供一组**合成示意输入与真实脚本运行输出**（非平台正式测试案例答案），用于演示 `digitize.py` 的输入契约与可编辑矢量产出格式。

> 注：按提交包纯文本规范，本目录不附带 `.png` 二进制图片；`data.csv` 与 `figure.svg` 由 `digitize.py` 在临时渲染的 150 DPI 合成双曲线 PNG 图像上实际运行生成。

## 文件清单

- `meta.json`：双系列电池放电曲线（`0.1 C`、`1 C`）坐标与系列元数据示例。
- `data.csv`：由 `digitize.py` 恢复的曲线数值表（固定表头 `series,x,y`）。
- `figure.svg`：由 `digitize.py` 重绘的纯矢量可编辑 SVG（原生 `<text>` 轴名/刻度/标题/图例、同色 `<polyline>` 数据曲线、零 `<image>` 嵌入、扁平绝对坐标）。

## 复现调用方式

将任意符合契约的曲线图片（PNG/JPG）与 `example/meta.json` 作为输入执行：

```bash
python digitize.py <your_plot.png> example/meta.json ./out_example
```

运行后将在 `./out_example` 中生成 `data.csv`、`figure.svg`（及运行摘要 `result.json`）。
