---
name: curve-digitizer
description: >-
  Recover numerical data tables (data.csv) and redraw genuinely editable pure-vector
  SVG figures (figure.svg) from 2D scientific curve or vertical-stick plot images
  (PNG/JPG) paired with coordinate metadata (meta.json). Supports linear, log, and
  box-height-proportional y-axes, multi-series color separation, crossing curves,
  gridlines, in-plot legends, low-res PNG, JPEG artifacts, markers, and sticks.
---

# Curve Image Data Recovery & Editable Vector Redrawing (`curve-digitizer`)

Use this Skill whenever you need to digitize a 2D scientific line plot or vertical-stick (`sticks`) plot image (`PNG` / `JPG`) accompanied by `meta.json`, producing:

1. `data.csv` — UTF-8 table with fixed header `series,x,y` representing visually recoverable curves/sticks.
2. `figure.svg` — Pure editable vector SVG with native `<text>` labels/ticks/legend, series-colored stroked `<polyline>`/`<line>` vector primitives, calibrated plot-box display domain, flat absolute coordinates, and **zero embedded raster `<image>`**.

---

## Scope & Boundaries

- **Supported**:
  - 2D Cartesian plots (`kind: "line"` and/or `kind: "sticks"`), single or multi-series, solid/dashed lines, solid/hollow markers, sharp spectral peaks (e.g., XRD/Raman), plateaus with steep drops, crossing series, light gridlines, framed/semi-transparent/frameless/multi-column legends, full 4-sided boxes and despined L-shaped axes, outward and inward tick marks, transparent RGBA PNGs, low-res PNGs, and JPEG 4:2:0 compressed images.
  - Linear X-axis; linear, logarithmic (`y_scale: "log"`), or box-height-proportional (`y_ticks: []`, bottom `0.0` to top `1.0`) Y-axis; default tight limits and non-default padded plot-box ranges.
- **Not Supported (Explicit Limits)**:
  - Recovered numbers are visual pixel estimates from the raster figure, **not** lost raw experimental instrument logs.
  - Never embeds the original raster PNG/JPG inside `figure.svg`.
  - Not intended for arbitrary natural photographs, 3D plots, polar/ternary charts, dual Y-axes, engineering CAD drawings, or blind digitization without coordinate metadata.

---

## Runtime Dependencies & Invocation

- **Runtime script**: `<SKILL_DIR>/digitize.py` (located at package root).
- **Dependencies**: Python 3.10+ standard library + `Pillow` (`PIL`) + `NumPy` (compatible with NumPy 1.2x and 2.x; no `OpenCV`, `SciPy`, `Matplotlib`, or deep-learning weights required).
- **Exact CLI command**:

```bash
python <SKILL_DIR>/digitize.py <image_path> <meta.json> <output_dir>
```

---

## Input Contract (`meta.json`)

Canonical flat schema (aliases such as `x_label`/`y_label` or nested `x_axis`/`y_axis` are also accepted as fallbacks):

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

- `x_ticks`: numeric list (`>= 2` values, linear axis; zero and negative numbers preserved).
- `y_ticks`: numeric list (linear or positive log ticks) **or empty `[]`** (maps plot-box height proportionally from bottom `0.0` to top `1.0`; numeric Y tick text is omitted in `figure.svg`).
- `y_scale`: `"linear"` or `"log"`.
- `xlabel`, `ylabel`, optional `title`: copied verbatim as native XML-escaped `<text>` elements.
- `series[]`: `name`, `color` (3/6/8-digit HEX, `rgb()`, or CSS/`matplotlib` named colors), `kind` (`"line"` or `"sticks"`).

---

## Step-by-Step Workflow

1. **Inspect Inputs**: Verify `<image_path>` (PNG/JPG) and `<meta.json>` exist and are readable; ensure `<output_dir>` is writable.
2. **Execute Deterministic Digitization**: Run `python <SKILL_DIR>/digitize.py <image_path> <meta.json> <output_dir>`. Internally the script executes seven deterministic stages:
   - **Stage 0 (Image Prep)**: Alpha-composites transparent `RGBA`/`LA`/`P` PNGs onto white `(255,255,255)` before RGB conversion; estimates outer and plot-interior backgrounds independently.
   - **Stage 1 (Meta Parsing)**: Normalizes flat keys, colors, `y_mode ∈ {linear, log, ratio}`, and explicit `0` ticks.
   - **Stage 2 (Corner-Closed Spine Detection)**: Jointly locates the bottom-left L-corner spines, traces exact 1–3 px spine stroke endpoints (excluding outward ticks), and enforces corner closure for top/right spines so black horizontal curve plateaus cannot mimic spines and despined L-plots retain exact bounds.
   - **Stage 3 (Hierarchical Tick Calibration)**: Scans outward ticks first (isolated from interior sticks/curves), falling back to strictly truncated spine-colored inward ticks only if outward ticks are absent; separates major vs minor ticks by perpendicular stroke length; aligns known linear/`log10` tick ratios with an unexplained-major-tick penalty and coarse outer label-block disambiguation (never averaging superscript text centroids into coordinates), then extrapolates to the true plot-box domain under hard monotonic orientation constraints.
   - **Stage 4 (Safe Interior Cleaning)**: Masks only confirmed inward tick stubs, removes low-chroma gray gridlines strictly within local median grid luminance (preserving darker black curves and colored series), and isolates framed/semi-transparent/frameless/multi-column legends with tight bounding boxes and anti-overmask guardrails.
   - **Stage 5 (Color Separation & Dual Extraction)**: Combines sRGB background-to-series mixing-ray projection, CIE Lab distance, and 3×3 JPEG 4:2:0 luminance×chroma weighting with chromatic-vs-black isolation.
     - `line`: merges hollow white-centered markers, runs interval-gap peak-preserving Viterbi tracking (preserving sharp XRD crests and steep cliffs), bridges only internal dashed/crossing/legend gaps without endpoint extrapolation, and applies normalized Ramer-Douglas-Peucker simplification.
     - `sticks`: detects true baseline (`y=0` including negative bars, bottom spine, or floating 5% `ymargin` bottom-mode row), traces upward/downward across foreign curve crossings, and splits close doublets via local valley analysis while keeping flat wide bars intact.
   - **Stage 6 (Collision-Free Editable SVG)**: Emits flat-coordinate pure XML SVG with `#222222` frame/ticks (preventing `#000000` curve collisions), filled `<rect stroke="none">` multi-series legend swatches (preventing stroked primitive count collisions), series-colored `<polyline>` for `line` and `<line stroke="#...">` for `sticks` (never `<rect>`), float-parsable tick `<text>` (no Unicode superscripts), exact calibrated box display domain, and zero `<image>`.
3. **Verify Outputs**:
   - Confirm `<output_dir>/data.csv` has exact header `series,x,y`, finite numbers, and all expected series.
   - Confirm `<output_dir>/figure.svg` parses as valid XML, contains zero `<image>`/`base64`, preserves all required native `<text>` labels and ticks, and represents every series with true stroked vector geometry.
   - Check `<output_dir>/result.json` (`status: "complete"`, `audit_issues: []`, reasonable `x_domain`/`y_domain` and `series_counts`).

---

## Error Handling & Troubleshooting

- **Non-zero exit**: Occurs only for invalid CLI invocation, missing input files, or malformed `meta.json` lacking at least two `x_ticks`. Fix input paths/metadata and re-run.
- **Partial/occluded segments**: If an opaque legend completely covers a nonlinear curve extremum, the interior gap is bridged linearly; verify visually against the source image when extreme precision is required inside occluded zones.
- **Minimal Example**: See `example/README.md`, `example/meta.json`, `example/data.csv`, and `example/figure.svg` for a real script-generated synthetic illustration.
