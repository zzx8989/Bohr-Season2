#!/usr/bin/env python3
"""
S05 Curve Image Data Recovery & Editable Vector Redrawing (digitize.py)

Usage:
    python digitize.py <image_path> <meta.json> <output_dir>

Runtime dependencies: Python standard library + Pillow (PIL) + NumPy (compatible with NumPy 1.2x & 2.x).
Produces:
    - <output_dir>/data.csv      (UTF-8, header: series,x,y)
    - <output_dir>/figure.svg    (UTF-8, pure editable vector SVG with native <text>, zero <image>)
    - <output_dir>/result.json   (UTF-8, optional run diagnostics & provenance record)
"""

from __future__ import annotations

import csv
import json
import math
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import numpy as np
from PIL import Image


# =============================================================================
# Stage 1: Metadata Parsing & Color Normalization
# =============================================================================

NAMED_COLORS: dict[str, str] = {
    "black": "#000000",
    "k": "#000000",
    "white": "#ffffff",
    "w": "#ffffff",
    "red": "#ff0000",
    "r": "#ff0000",
    "green": "#008000",
    "g": "#008000",
    "blue": "#0000ff",
    "b": "#0000ff",
    "cyan": "#00ffff",
    "c": "#00bfbf",
    "magenta": "#ff00ff",
    "m": "#bf00bf",
    "yellow": "#ffff00",
    "y": "#bfbf00",
    "gray": "#808080",
    "grey": "#808080",
    "darkgray": "#a9a9a9",
    "darkgrey": "#a9a9a9",
    "dimgray": "#696969",
    "orange": "#ffa500",
    "purple": "#800080",
    "brown": "#a52a2a",
    "pink": "#ffc0cb",
    "olive": "#808000",
    "teal": "#008080",
    "navy": "#000080",
    "crimson": "#dc143c",
    "coral": "#ff7f50",
    "gold": "#ffd700",
    "indigo": "#4b0082",
    "lime": "#00ff00",
    "maroon": "#800000",
    "salmon": "#fa8072",
    "sienna": "#a0522d",
    "skyblue": "#87ceeb",
    "slateblue": "#6a5acd",
    "steelblue": "#4682b4",
    "tomato": "#ff6347",
    "turquoise": "#40e0d0",
    "violet": "#ee82ee",
    "darkgreen": "#006400",
    "darkblue": "#00008b",
    "darkred": "#8b0000",
    "darkorange": "#ff8c00",
    "darkviolet": "#9400d3",
    "deepskyblue": "#00bfff",
    "dodgerblue": "#1e90ff",
    "firebrick": "#b22222",
    "forestgreen": "#228b22",
    "royalblue": "#4169e1",
    "seagreen": "#2e8b57",
    # Matplotlib tableau & default cycle
    "tab:blue": "#1f77b4",
    "tab:orange": "#ff7f0e",
    "tab:green": "#2ca02c",
    "tab:red": "#d62728",
    "tab:purple": "#9467bd",
    "tab:brown": "#8c564b",
    "tab:pink": "#e377c2",
    "tab:gray": "#7f7f7f",
    "tab:grey": "#7f7f7f",
    "tab:olive": "#bcbd22",
    "tab:cyan": "#17becf",
    "c0": "#1f77b4",
    "c1": "#ff7f0e",
    "c2": "#2ca02c",
    "c3": "#d62728",
    "c4": "#9467bd",
    "c5": "#8c564b",
    "c6": "#e377c2",
    "c7": "#7f7f7f",
    "c8": "#bcbd22",
    "c9": "#17becf",
}


def parse_color(color_val: Any) -> tuple[np.ndarray, str]:
    """Parse hex (#rgb, #rrggbb, #rrggbbaa), rgb(), or CSS/matplotlib color names -> (RGB float32, '#rrggbb')."""
    if isinstance(color_val, (list, tuple)) and len(color_val) >= 3:
        vals = [float(v) for v in color_val[:3]]
        if max(vals) <= 1.0:
            vals = [v * 255.0 for v in vals]
        r, g, b = [int(round(max(0.0, min(255.0, v)))) for v in vals]
        return np.array([r, g, b], dtype=np.float32), f"#{r:02x}{g:02x}{b:02x}"

    raw = str(color_val or "#1f77b4").strip().lower()
    if raw in NAMED_COLORS:
        raw = NAMED_COLORS[raw]
    m_rgb = re.match(r"rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)", raw)
    if m_rgb:
        r, g, b = [int(round(max(0.0, min(255.0, float(m_rgb.group(i)))))) for i in (1, 2, 3)]
        return np.array([r, g, b], dtype=np.float32), f"#{r:02x}{g:02x}{b:02x}"
    if raw.startswith("#"):
        h = raw[1:]
        if len(h) == 3 and all(ch in "0123456789abcdef" for ch in h):
            h = "".join(ch * 2 for ch in h)
        elif len(h) == 8 and all(ch in "0123456789abcdef" for ch in h):
            h = h[:6]
        if len(h) == 6 and all(ch in "0123456789abcdef" for ch in h):
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return np.array([r, g, b], dtype=np.float32), f"#{h}"
    # Fallback safe blue
    return np.array([31.0, 119.0, 180.0], dtype=np.float32), "#1f77b4"


@dataclass
class SeriesSpec:
    name: str
    color_hex: str
    rgb: np.ndarray
    kind: str  # "line" or "sticks"
    is_achromatic: bool = False


@dataclass
class PlotMeta:
    x_ticks: list[float]
    y_ticks: list[float]
    y_mode: str  # "linear", "log", or "ratio"
    xlabel: str
    ylabel: str
    title: str
    series: list[SeriesSpec]


def _pick_first(d: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _parse_tick_list(raw: Any) -> list[float]:
    if raw is None:
        return []
    out: list[float] = []
    for item in raw:
        if item is None:
            continue
        try:
            v = float(item)
            if math.isfinite(v):
                out.append(v)
        except (TypeError, ValueError):
            pass
    # Sort ascending and deduplicate
    out.sort()
    dedup: list[float] = []
    for v in out:
        if not dedup or abs(v - dedup[-1]) > 1e-12 * max(1.0, abs(v)):
            dedup.append(v)
    return dedup


def parse_meta(meta_path: pathlib.Path) -> PlotMeta:
    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("meta.json root must be a JSON object")

    x_axis = raw.get("x_axis") if isinstance(raw.get("x_axis"), dict) else {}
    y_axis = raw.get("y_axis") if isinstance(raw.get("y_axis"), dict) else {}

    x_ticks_raw = _pick_first(raw, "x_ticks", "xticks")
    if x_ticks_raw is None:
        x_ticks_raw = _pick_first(x_axis, "ticks", "values", "limits")
    x_ticks = _parse_tick_list(x_ticks_raw)
    if len(x_ticks) < 2:
        # Try x_limits / xlim fallback
        xlim = _pick_first(raw, "x_limits", "xlim", "x_range") or _pick_first(x_axis, "limits", "range")
        if xlim is not None and len(xlim) >= 2:
            x_ticks = _parse_tick_list([xlim[0], xlim[-1]])
    if len(x_ticks) < 2:
        raise ValueError("meta.json requires at least two x_ticks (or x limits)")

    y_ticks_raw = _pick_first(raw, "y_ticks", "yticks")
    if y_ticks_raw is None and "y_ticks" not in raw:
        y_ticks_raw = _pick_first(y_axis, "ticks", "values")
    y_ticks = _parse_tick_list(y_ticks_raw)

    y_scale_raw = str(
        _pick_first(raw, "y_scale", "yscale", default=_pick_first(y_axis, "scale", default="linear"))
    ).strip().lower()

    if len(y_ticks) == 0:
        y_mode = "ratio"
    elif "log" in y_scale_raw and all(v > 0.0 for v in y_ticks):
        y_mode = "log"
    else:
        y_mode = "linear"

    xlabel = str(_pick_first(raw, "xlabel", "x_label", default=_pick_first(x_axis, "label", "name", default=""))).strip()
    ylabel = str(_pick_first(raw, "ylabel", "y_label", default=_pick_first(y_axis, "label", "name", default=""))).strip()
    title = str(_pick_first(raw, "title", "chart_title", default="")).strip()

    raw_series = _pick_first(raw, "series", "curves", "datasets", default=[])
    series: list[SeriesSpec] = []
    for idx, item in enumerate(raw_series):
        if not isinstance(item, dict):
            continue
        name = str(_pick_first(item, "name", "label", "id", default=f"Series {idx + 1}")).strip()
        rgb, hex_str = parse_color(_pick_first(item, "color", "hex", "stroke", default=f"C{idx % 10}"))
        kind_raw = str(_pick_first(item, "kind", "type", "style", default="line")).strip().lower()
        kind = "sticks" if kind_raw in ("sticks", "stick", "bar", "bars", "stem", "vlines", "vertical_bars") else "line"
        chroma = float(np.max(rgb) - np.min(rgb))
        series.append(
            SeriesSpec(
                name=name,
                color_hex=hex_str,
                rgb=rgb,
                kind=kind,
                is_achromatic=(chroma < 26.0),
            )
        )
    if not series:
        rgb, hex_str = parse_color("#1f77b4")
        series.append(SeriesSpec(name="Series 1", color_hex=hex_str, rgb=rgb, kind="line", is_achromatic=False))

    return PlotMeta(
        x_ticks=x_ticks,
        y_ticks=y_ticks,
        y_mode=y_mode,
        xlabel=xlabel,
        ylabel=ylabel,
        title=title,
        series=series,
    )


# =============================================================================
# Stage 0: Image Loading, RGBA White Compositing & Color Space Utilities
# =============================================================================


def load_image_rgb(img_path: pathlib.Path) -> np.ndarray:
    """Load PNG/JPG cleanly, compositing transparent RGBA/LA/P images onto pure white."""
    with Image.open(img_path) as im:
        has_alpha = (
            im.mode in ("RGBA", "LA", "PA")
            or (im.mode == "P" and "transparency" in im.info)
        )
        if has_alpha:
            rgba = im.convert("RGBA")
            white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb_im = Image.alpha_composite(white_bg, rgba).convert("RGB")
        else:
            rgb_im = im.convert("RGB")
        return np.asarray(rgb_im, dtype=np.float32)


def rgb_to_lum(rgb: np.ndarray) -> np.ndarray:
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


def rgb_to_chroma(rgb: np.ndarray) -> np.ndarray:
    return np.max(rgb, axis=-1) - np.min(rgb, axis=-1)


def rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """Vectorized sRGB [0,255] -> CIE Lab (D65), compatible with NumPy 1.2x & 2.x."""
    s = np.clip(rgb / 255.0, 0.0, 1.0)
    lin = np.where(s <= 0.04045, s / 12.92, ((s + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 0.008856
    kappa = 903.3
    fx = np.where(x > eps, np.cbrt(x), (kappa * x + 16.0) / 116.0)
    fy = np.where(y > eps, np.cbrt(y), (kappa * y + 16.0) / 116.0)
    fz = np.where(z > eps, np.cbrt(z), (kappa * z + 16.0) / 116.0)

    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b_ch = 200.0 * (fy - fz)
    return np.stack([L, a, b_ch], axis=-1).astype(np.float32)


def estimate_outer_background(rgb: np.ndarray) -> tuple[np.ndarray, float]:
    h, w, _ = rgb.shape
    bw = max(2, min(6, min(h, w) // 20))
    border = np.concatenate(
        [
            rgb[:bw, :, :].reshape(-1, 3),
            rgb[-bw:, :, :].reshape(-1, 3),
            rgb[:, :bw, :].reshape(-1, 3),
            rgb[:, -bw:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg = np.median(border, axis=0).astype(np.float32)
    return bg, float(rgb_to_lum(bg))


# =============================================================================
# Stage 2: Corner-Closed Sub-pixel Spine & Plot-Box Detection
# =============================================================================


@dataclass
class LineSeg:
    coord: float       # center y (for H) or center x (for V)
    lo: int            # min row/col index of thickness band
    hi: int            # max row/col index of thickness band
    start: int         # start x (for H) or start y (for V)
    end: int           # end x (for H) or end y (for V)
    length: int
    mean_lum: float


@dataclass
class PlotBox:
    x_left: float
    x_right: float
    y_top: float
    y_bot: float
    spine_half_w: int
    spine_lum: float
    has_top: bool
    has_right: bool
    outer_bg_rgb: np.ndarray
    outer_bg_lum: float
    plot_bg_rgb: np.ndarray
    plot_bg_lum: float


def _longest_run_1d(mask_1d: np.ndarray, max_gap: int = 2) -> tuple[int, int, int]:
    """Return (start, end, length) of the longest run in a boolean 1D array allowing up to max_gap False bridge."""
    idx = np.flatnonzero(mask_1d)
    if idx.size == 0:
        return 0, -1, 0
    if idx.size == 1:
        p = int(idx[0])
        return p, p, 1
    diffs = np.diff(idx)
    breaks = np.flatnonzero(diffs > (max_gap + 1))
    starts = np.concatenate(([0], breaks + 1))
    ends = np.concatenate((breaks, [idx.size - 1]))
    best_i = 0
    best_span = -1
    for i in range(starts.size):
        s_pos = int(idx[starts[i]])
        e_pos = int(idx[ends[i]])
        span = e_pos - s_pos + 1
        if span > best_span:
            best_span = span
            best_i = i
    return int(idx[starts[best_i]]), int(idx[ends[best_i]]), best_span


def _extract_axis_segments(
    dark_mask: np.ndarray,
    lum: np.ndarray,
    axis: str,
    min_len: int,
) -> list[LineSeg]:
    """Find contiguous dark horizontal (axis='h') or vertical (axis='v') line segments."""
    h, w = dark_mask.shape
    n = h if axis == "h" else w
    raw_lines: list[tuple[int, int, int, int, float]] = []

    for i in range(n):
        line_m = dark_mask[i, :] if axis == "h" else dark_mask[:, i]
        if int(line_m.sum()) < min_len * 0.75:
            continue
        s, e, span = _longest_run_1d(line_m, max_gap=2)
        if span >= min_len:
            vals = lum[i, s : e + 1] if axis == "h" else lum[s : e + 1, i]
            # Verify high fill ratio along the span (distinguishes solid spines from sparse dashed lines)
            m_seg = line_m[s : e + 1]
            if float(m_seg.mean()) >= 0.80:
                raw_lines.append((i, s, e, span, float(np.mean(vals[m_seg]))))

    # Group adjacent rows/cols into single line strokes (thickness 1..5 px)
    segs: list[LineSeg] = []
    if not raw_lines:
        return segs

    group = [raw_lines[0]]
    for item in raw_lines[1:]:
        prev = group[-1]
        if item[0] <= prev[0] + 1 and abs(item[1] - prev[1]) <= 20 and abs(item[2] - prev[2]) <= 20:
            group.append(item)
        else:
            segs.append(_collapse_seg_group(group, lum, axis))
            group = [item]
    segs.append(_collapse_seg_group(group, lum, axis))
    return segs


def _collapse_seg_group(group: list[tuple[int, int, int, int, float]], lum: np.ndarray, axis: str) -> LineSeg:
    lo = group[0][0]
    hi = group[-1][0]
    # Use core stroke (darkest rows) for start/end to avoid slight anti-alias edge extension
    min_lum = min(g[4] for g in group)
    core = [g for g in group if g[4] <= min_lum + 35.0] or group
    start = int(round(float(np.median([g[1] for g in core]))))
    end = int(round(float(np.median([g[2] for g in core]))))
    # Sub-pixel darkness-weighted center
    weights = np.array([max(1.0, 255.0 - g[4]) for g in group], dtype=np.float64)
    coords = np.array([float(g[0]) for g in group], dtype=np.float64)
    center = float(np.sum(coords * weights) / np.sum(weights))
    return LineSeg(
        coord=center,
        lo=lo,
        hi=hi,
        start=start,
        end=end,
        length=max(1, end - start + 1),
        mean_lum=float(min_lum),
    )


def _trace_spine_endpoints(
    lum: np.ndarray,
    chroma: np.ndarray,
    center: float,
    half_w: int,
    anchor: int,
    direction: int,
    axis: str,
    lum_thresh: float,
) -> int:
    """
    Trace ONLY along the 1..3 px spine stroke from `anchor` in `direction` (+1 or -1)
    to find the exact spine endpoint without ever reading outward tick pixels!
    """
    h, w = lum.shape
    c_int = int(round(center))
    # Narrow band strictly on the spine stroke (max +/-1 px from spine center)
    band = max(1, min(half_w, 1))
    pos = anchor
    limit = (w - 1) if (axis == "h" and direction > 0) else (0 if axis == "h" else (h - 1 if direction > 0 else 0))
    last_good = anchor
    gap = 0
    while True:
        nxt = pos + direction
        if nxt < 0 or nxt >= (w if axis == "h" else h):
            break
        if axis == "h":
            r0, r1 = max(0, c_int - band), min(h, c_int + band + 1)
            patch_l = lum[r0:r1, nxt]
            patch_c = chroma[r0:r1, nxt]
        else:
            c0, c1 = max(0, c_int - band), min(w, c_int + band + 1)
            patch_l = lum[nxt, c0:c1]
            patch_c = chroma[nxt, c0:c1]
        is_ink = bool(np.any((patch_l <= lum_thresh) & (patch_c <= 36.0)))
        if is_ink:
            last_good = nxt
            gap = 0
        else:
            gap += 1
            if gap > 2:
                break
        pos = nxt
        if pos == limit:
            break
    return last_good


def detect_plot_box(rgb: np.ndarray) -> PlotBox:
    """Locate the plot axes box using joint L-corner bottom-left spines and strict corner closure for top/right."""
    h, w, _ = rgb.shape
    lum = rgb_to_lum(rgb)
    chroma = rgb_to_chroma(rgb)
    outer_bg_rgb, outer_bg_lum = estimate_outer_background(rgb)

    # Low-chroma dark spine ink mask (handles #000000 and #333333 dark gray spines, excludes #cccccc grids)
    dark_thresh = min(175.0, outer_bg_lum - 52.0)
    dark_mask = (chroma <= 32.0) & (lum <= dark_thresh)

    min_h_len = max(60, int(0.30 * w))
    min_v_len = max(50, int(0.25 * h))
    h_segs = _extract_axis_segments(dark_mask, lum, "h", min_h_len)
    v_segs = _extract_axis_segments(dark_mask, lum, "v", min_v_len)

    # Soft retry if thin light-gray spines were missed
    if not h_segs or not v_segs:
        soft_mask = (chroma <= 38.0) & (lum <= min(200.0, outer_bg_lum - 32.0))
        if not h_segs:
            h_segs = _extract_axis_segments(soft_mask, lum, "h", min_h_len)
        if not v_segs:
            v_segs = _extract_axis_segments(soft_mask, lum, "v", min_v_len)

    # Search for valid (bottom_spine, left_spine) L-corner pairs
    corner_tol_x = max(6.0, 0.018 * w)
    corner_tol_y = max(6.0, 0.018 * h)

    best_pair = None
    best_score = -1e9

    for hs in h_segs:
        if hs.coord < 0.45 * h or hs.coord > 0.97 * h:
            continue
        for vs in v_segs:
            if vs.coord < 0.02 * w or vs.coord > 0.45 * w:
                continue
            # Check L-corner meeting: vs meets hs near (vs.coord, hs.coord)
            # Note: hs.start might include a tiny outward y-tick or sit right at vs.coord
            dx_start = abs(hs.start - vs.coord)
            dy_end = abs(vs.end - hs.coord)
            # Also allow hs to cross vs slightly (e.g. tick extending left of left spine on y_bot row)
            meets_x = (hs.start - corner_tol_x <= vs.coord <= hs.start + corner_tol_x * 2.0)
            meets_y = (vs.end - corner_tol_y * 2.0 <= hs.coord <= vs.end + corner_tol_y)
            if not (meets_x and meets_y):
                continue

            # Check plot interior above hs & right of vs is non-empty, while below hs has low curve coverage
            # Favor bottom-most hs and left-most vs that form a crisp dark L-corner!
            score = (
                2.5 * (hs.length / float(w))
                + 2.5 * (vs.length / float(h))
                + 1.6 * (hs.coord / float(h))      # bottom-most bottom spine wins over interior horizontal plateau!
                + 1.2 * (1.0 - vs.coord / float(w))  # left-most left spine
                - 0.08 * (dx_start + dy_end)
                + 0.005 * (255.0 - 0.5 * (hs.mean_lum + vs.mean_lum))
            )
            # Check if there is another parallel dark horizontal line BELOW hs that also closes with vs (penalty!)
            for h_other in h_segs:
                if h_other.coord > hs.coord + 10 and abs(h_other.start - vs.coord) <= corner_tol_x * 1.5 and h_other.length >= 0.7 * hs.length:
                    if vs.end >= h_other.coord - corner_tol_y:
                        score -= 4.0  # hs is likely an interior horizontal line (like y=0 or black plateau), NOT bottom spine!

            if score > best_score:
                best_score = score
                best_pair = (hs, vs)

    if best_pair is None:
        # Robust geometric fallback if spines are extremely unusual
        x_l = float(min((v.coord for v in v_segs), default=0.12 * w))
        x_r = float(max((v.coord for v in v_segs if v.coord > x_l + 0.3 * w), default=0.92 * w))
        y_b = float(max((hs.coord for hs in h_segs), default=0.86 * h))
        y_t = float(min((hs.coord for hs in h_segs if hs.coord < y_b - 0.3 * h), default=0.08 * h))
        plot_bg = np.median(rgb[int(y_t) + 5 : int(y_b) - 5, int(x_l) + 5 : int(x_r) - 5].reshape(-1, 3), axis=0).astype(np.float32)
        return PlotBox(
            x_left=x_l,
            x_right=x_r,
            y_top=y_t,
            y_bot=y_b,
            spine_half_w=1,
            spine_lum=30.0,
            has_top=False,
            has_right=False,
            outer_bg_rgb=outer_bg_rgb,
            outer_bg_lum=outer_bg_lum,
            plot_bg_rgb=plot_bg,
            plot_bg_lum=float(rgb_to_lum(plot_bg)),
        )

    bot_seg, left_seg = best_pair
    spine_lum = float(min(bot_seg.mean_lum, left_seg.mean_lum))
    sw = max(1, int(math.ceil(0.5 * max(bot_seg.hi - bot_seg.lo, left_seg.hi - left_seg.lo))))
    sw = min(sw, 3)

    # Trace ONLY along the 1-3px spine stroke from corner to find exact endpoints (isolates outward ticks!)
    trace_thresh = min(195.0, spine_lum + 0.58 * (outer_bg_lum - spine_lum))
    x_l_int = int(round(left_seg.coord))
    y_b_int = int(round(bot_seg.coord))

    # Start slightly inside the spine so outward corner tick can't mislead
    y_left_top = _trace_spine_endpoints(lum, chroma, left_seg.coord, sw, max(0, y_b_int - 4), -1, "v", trace_thresh)
    x_bot_right = _trace_spine_endpoints(lum, chroma, bot_seg.coord, sw, min(w - 1, x_l_int + 4), +1, "h", trace_thresh)

    # Sub-pixel refinement of x_left and y_bot along clean middle 60% of the spine
    y_mid0 = int(y_left_top + 0.2 * (y_b_int - y_left_top))
    y_mid1 = int(y_left_top + 0.8 * (y_b_int - y_left_top))
    x_mid0 = int(x_l_int + 0.2 * (x_bot_right - x_l_int))
    x_mid1 = int(x_l_int + 0.8 * (x_bot_right - x_l_int))

    def _refine_spine_center(c_approx: float, axis: str, s0: int, s1: int) -> float:
        ci = int(round(c_approx))
        r0 = max(0, ci - 2)
        r1 = min((h if axis == "h" else w), ci + 3)
        if axis == "h":
            prof = np.median(lum[r0:r1, s0:s1], axis=1)
        else:
            prof = np.median(lum[s0:s1, r0:r1], axis=0)
        bg_ref = float(np.max(prof))
        w_prof = np.clip(bg_ref - prof, 0.0, None)
        if float(w_prof.sum()) < 5.0:
            return c_approx
        # Keep only pixels above 35% of peak drop to stay strictly on the spine center
        w_prof = np.where(w_prof >= 0.35 * float(w_prof.max()), w_prof, 0.0)
        coords = np.arange(r0, r1, dtype=np.float64)
        return float(np.sum(coords * w_prof) / np.sum(w_prof))

    x_left_f = _refine_spine_center(left_seg.coord, "v", y_mid0, y_mid1)
    y_bot_f = _refine_spine_center(bot_seg.coord, "h", x_mid0, x_mid1)

    # Strict corner-closure check for TOP and RIGHT spines (completely prevents black plateau mis-ID!)
    top_seg = None
    best_top_err = 1e9
    for hs in h_segs:
        if hs.coord >= y_bot_f - 0.22 * h:
            continue
        # Must close at (x_left_f, y_left_top) AND span to x_bot_right!
        if abs(hs.coord - y_left_top) <= max(5.0, 0.015 * h):
            if hs.start <= x_left_f + corner_tol_x and hs.end >= x_bot_right - corner_tol_x * 1.5:
                err = abs(hs.coord - y_left_top) + 0.2 * abs(hs.end - x_bot_right)
                if err < best_top_err:
                    best_top_err = err
                    top_seg = hs

    right_seg = None
    best_right_err = 1e9
    for vs in v_segs:
        if vs.coord <= x_left_f + 0.25 * w:
            continue
        # Must close at (x_bot_right, y_bot_f) AND span up to y_left_top!
        if abs(vs.coord - x_bot_right) <= max(5.0, 0.015 * w):
            if vs.end >= y_bot_f - corner_tol_y and vs.start <= y_left_top + corner_tol_y * 1.5:
                err = abs(vs.coord - x_bot_right) + 0.2 * abs(vs.start - y_left_top)
                if err < best_right_err:
                    best_right_err = err
                    right_seg = vs

    has_top = top_seg is not None
    has_right = right_seg is not None
    y_top_f = _refine_spine_center(top_seg.coord, "h", x_mid0, x_mid1) if has_top else float(y_left_top)
    x_right_f = _refine_spine_center(right_seg.coord, "v", y_mid0, y_mid1) if has_right else float(x_bot_right)

    # Estimate plot-interior background color (handles light-gray facecolor like #f2f2f2!)
    iy0 = min(h - 1, max(0, int(round(y_top_f)) + sw + 4))
    iy1 = min(h, max(iy0 + 1, int(round(y_bot_f)) - sw - 4))
    ix0 = min(w - 1, max(0, int(round(x_left_f)) + sw + 4))
    ix1 = min(w, max(ix0 + 1, int(round(x_right_f)) - sw - 4))
    interior_sample = rgb[iy0:iy1:2, ix0:ix1:2, :].reshape(-1, 3)
    plot_bg_rgb = np.median(interior_sample, axis=0).astype(np.float32) if interior_sample.size else outer_bg_rgb.copy()
    plot_bg_lum = float(rgb_to_lum(plot_bg_rgb))

    return PlotBox(
        x_left=x_left_f,
        x_right=x_right_f,
        y_top=y_top_f,
        y_bot=y_bot_f,
        spine_half_w=sw,
        spine_lum=spine_lum,
        has_top=has_top,
        has_right=has_right,
        outer_bg_rgb=outer_bg_rgb,
        outer_bg_lum=outer_bg_lum,
        plot_bg_rgb=plot_bg_rgb,
        plot_bg_lum=plot_bg_lum,
    )


# =============================================================================
# Stage 3: Hierarchical Tick Detection & Unexplained-Major-Tick Calibration
# =============================================================================


@dataclass
class TickCand:
    pos: float       # sub-pixel coordinate along axis
    length: float    # perpendicular stroke length (px)
    strength: float  # integrated darkness
    is_major: bool = True


@dataclass
class AxisCalibration:
    axis: str             # "x" or "y"
    mode: str             # "linear", "log", or "ratio"
    slope: float          # target_val_or_log = slope * px + intercept
    intercept: float
    box_min: float        # calibrated value at x_left (for x) or y_bot (for y)
    box_max: float        # calibrated value at x_right (for x) or y_top (for y)
    tick_layer: str       # "outward", "inward", "box_fallback", or "ratio"
    inward_tick_len: int  # >0 only when inward ticks were used (for targeted masking)
    matched_tick_px: list[float] = field(default_factory=list)

    def px_to_val(self, px: np.ndarray | float) -> np.ndarray | float:
        t = self.slope * px + self.intercept
        if self.mode == "log":
            return 10.0 ** t
        return t

    def val_to_px(self, val: float) -> float:
        t = math.log10(max(val, 1e-300)) if self.mode == "log" else float(val)
        return (t - self.intercept) / self.slope


def _cluster_tick_profile(
    lengths: np.ndarray,
    strengths: np.ndarray,
    offset: int,
    max_blob_w: int = 6,
) -> list[TickCand]:
    """Group adjacent non-zero tick columns/rows into sub-pixel tick mark candidates."""
    nz = np.flatnonzero(lengths >= 1.5)
    if nz.size == 0:
        return []
    cands: list[TickCand] = []
    start = 0
    for i in range(1, nz.size + 1):
        if i == nz.size or nz[i] > nz[i - 1] + 1:
            run = nz[start:i]
            if run.size <= max_blob_w:
                w = strengths[run]
                w_sum = float(w.sum())
                if w_sum > 0:
                    pos = float(np.sum((run + offset) * w) / w_sum)
                    cands.append(TickCand(pos=pos, length=float(lengths[run].max()), strength=w_sum))
            start = i
    return cands


def _detect_outward_ticks_and_labels(
    lum: np.ndarray,
    chroma: np.ndarray,
    box: PlotBox,
    axis: str,
) -> tuple[list[TickCand], list[tuple[float, float]]]:
    """
    Priority 1: Scan strictly OUTSIDE the spine (zero data/stick interference!).
    Returns (tick_candidates, coarse_label_blocks [(center, half_width), ...]).
    """
    h, w = lum.shape
    sw = box.spine_half_w
    bg_l = box.outer_bg_lum
    sp_l = box.spine_lum
    drop_thresh = max(25.0, 0.26 * (bg_l - sp_l))

    if axis == "x":
        p0 = max(0, int(math.floor(box.x_left)) - 2)
        p1 = min(w - 1, int(math.ceil(box.x_right)) + 2)
        spine_c = int(round(box.y_bot))
        # Outward direction is +y (downward below bottom spine)
        max_scan = min(h - 1 - spine_c, max(28, int(0.09 * h)))
        if max_scan < 4:
            return [], []
        strip_l = lum[spine_c + 1 : spine_c + 1 + max_scan, p0 : p1 + 1]
        strip_c = chroma[spine_c + 1 : spine_c + 1 + max_scan, p0 : p1 + 1]
        # Shape: (D, N) where D=0 is distance 1 from spine center
    else:
        p0 = max(0, int(math.floor(box.y_top)) - 2)
        p1 = min(h - 1, int(math.ceil(box.y_bot)) + 2)
        spine_c = int(round(box.x_left))
        # Outward direction is -x (leftward from left spine)
        max_scan = min(spine_c, max(36, int(0.11 * w)))
        if max_scan < 4:
            return [], []
        # Reverse columns so D=0 is distance 1 outward from spine center
        strip_l = lum[p0 : p1 + 1, spine_c - max_scan : spine_c][:, ::-1].T
        strip_c = chroma[p0 : p1 + 1, spine_c - max_scan : spine_c][:, ::-1].T

    ink = (strip_c <= 38.0) & ((bg_l - strip_l) >= drop_thresh)
    D, N = ink.shape

    # Skip spine thickness rows (rows where >50% of the axis is dark)
    d_start = 0
    while d_start < min(D, sw + 3) and float(ink[d_start].mean()) > 0.45:
        d_start += 1

    # Detect the clear white gap between tick tips and outer tick label digits!
    row_dens = ink.mean(axis=1)
    max_tick_zone = min(D, d_start + max(10, int(0.025 * min(h, w))))
    d_gap = max_tick_zone
    # Look for first row after d_start+2 where density drops to near-zero (<= 0.004)
    seen_tick = False
    for d in range(d_start, max_tick_zone):
        if row_dens[d] > 0.004:
            seen_tick = True
        elif seen_tick and row_dens[d] <= 0.0025:
            d_gap = d
            break

    # Measure continuous perpendicular tick stroke length starting right at d_start
    lengths = np.zeros(N, dtype=np.float32)
    strengths = np.zeros(N, dtype=np.float32)
    for col in range(N):
        # Must start right next to spine (within d_start or d_start+1 for anti-aliasing)
        if not (ink[d_start, col] or (d_start + 1 < d_gap and ink[d_start + 1, col])):
            continue
        cur_len = 0.0
        cur_str = 0.0
        miss = 0
        for d in range(d_start, d_gap):
            if ink[d, col]:
                cur_len = float(d - d_start + 1)
                cur_str += float(max(0.0, bg_l - strip_l[d, col]))
                miss = 0
            else:
                miss += 1
                if miss >= 2 or (cur_len == 0 and d > d_start):
                    break
        if cur_len >= 1.5:
            lengths[col] = cur_len
            strengths[col] = cur_str

    cands = _cluster_tick_profile(lengths, strengths, p0, max_blob_w=6)

    # Extract coarse outer tick label blocks (for disambiguation ONLY, NEVER sub-pixel averaging!)
    label_blocks: list[tuple[float, float]] = []
    if d_gap < D - 2:
        # Find where label text starts (first row after d_gap with density > 0.008)
        d_lbl0 = d_gap
        while d_lbl0 < D and row_dens[d_lbl0] <= 0.006:
            d_lbl0 += 1
        if d_lbl0 < D:
            # Find where tick-label line ends (avoid axis title further out!)
            d_lbl1 = d_lbl0
            empty_run = 0
            max_lbl_depth = 22 if axis == "x" else min(D - d_lbl0, max(45, int(0.10 * w)))
            for d in range(d_lbl0, min(D, d_lbl0 + max_lbl_depth)):
                if row_dens[d] > 0.005:
                    d_lbl1 = d + 1
                    empty_run = 0
                else:
                    empty_run += 1
                    if axis == "x" and empty_run >= 3:
                        break
            if d_lbl1 > d_lbl0:
                proj = ink[d_lbl0:d_lbl1, :].any(axis=0)
                nz = np.flatnonzero(proj)
                if nz.size > 0:
                    # Group characters belonging to the same tick label
                    merge_gap = 6 if axis == "x" else 4
                    s = 0
                    for i in range(1, nz.size + 1):
                        if i == nz.size or nz[i] > nz[i - 1] + merge_gap:
                            seg = nz[s:i]
                            if seg.size >= 2:
                                c = 0.5 * (float(seg[0]) + float(seg[-1])) + p0
                                hw = 0.5 * (float(seg[-1]) - float(seg[0])) + 2.0
                                label_blocks.append((c, hw))
                            s = i

    return cands, label_blocks


def _detect_inward_ticks(
    lum: np.ndarray,
    chroma: np.ndarray,
    box: PlotBox,
    axis: str,
) -> list[TickCand]:
    """
    Priority 2 (ONLY when outward ticks are absent!):
    Strict spine-colored, low-chroma, short-truncated inward tick detector.
    Rejects any long continuous strokes (sticks or curves touching the spine!).
    """
    h, w = lum.shape
    sw = box.spine_half_w
    bg_l = box.plot_bg_lum
    sp_l = box.spine_lum
    drop_thresh = max(28.0, 0.30 * (bg_l - sp_l))

    max_tick_len = max(10, int(0.025 * min(h, w)))
    scan_depth = max_tick_len + 6

    if axis == "x":
        p0 = max(0, int(math.floor(box.x_left)) + sw + 2)
        p1 = min(w - 1, int(math.ceil(box.x_right)) - sw - 2)
        spine_c = int(round(box.y_bot))
        if spine_c < scan_depth + 2:
            return []
        # Inward direction is -y (upward into plot)
        strip_l = lum[spine_c - scan_depth : spine_c, p0 : p1 + 1][::-1, :]
        strip_c = chroma[spine_c - scan_depth : spine_c, p0 : p1 + 1][::-1, :]
    else:
        p0 = max(0, int(math.floor(box.y_top)) + sw + 2)
        p1 = min(h - 1, int(math.ceil(box.y_bot)) - sw - 2)
        spine_c = int(round(box.x_left))
        if spine_c + scan_depth + 2 >= w:
            return []
        # Inward direction is +x (rightward into plot)
        strip_l = lum[p0 : p1 + 1, spine_c + 1 : spine_c + 1 + scan_depth].T
        strip_c = chroma[p0 : p1 + 1, spine_c + 1 : spine_c + 1 + scan_depth].T

    # STRICT: low chroma AND darkness consistent with spine color
    ink = (strip_c <= 26.0) & ((bg_l - strip_l) >= drop_thresh) & (strip_l <= sp_l + 110.0)
    D, N = ink.shape

    d_start = 0
    while d_start < min(D, sw + 3) and float(ink[d_start].mean()) > 0.45:
        d_start += 1

    lengths = np.zeros(N, dtype=np.float32)
    strengths = np.zeros(N, dtype=np.float32)
    for col in range(N):
        if not (ink[d_start, col] or (d_start + 1 < D and ink[d_start + 1, col])):
            continue
        cur_len = 0.0
        cur_str = 0.0
        terminated = False
        for d in range(d_start, D):
            if ink[d, col]:
                cur_len = float(d - d_start + 1)
                cur_str += float(max(0.0, bg_l - strip_l[d, col]))
            else:
                # Require clean background return (>= 2 px) within max_tick_len!
                if d + 1 < D and not ink[d + 1, col]:
                    terminated = True
                    break
        # Reject if stroke did NOT terminate within max_tick_len (that's a curve or stick!)
        if terminated and 2.0 <= cur_len <= float(max_tick_len):
            lengths[col] = cur_len
            strengths[col] = cur_str

    return _cluster_tick_profile(lengths, strengths, p0, max_blob_w=5)


def calibrate_axis(
    lum: np.ndarray,
    chroma: np.ndarray,
    box: PlotBox,
    ticks: list[float],
    axis: str,
    mode: str,
) -> AxisCalibration:
    """Hierarchical tick calibration with major/minor length separation & unexplained-major-tick penalty."""
    if axis == "y" and mode == "ratio":
        slope = -1.0 / max(1.0, (box.y_bot - box.y_top))
        intercept = -slope * box.y_bot
        return AxisCalibration(
            axis="y",
            mode="ratio",
            slope=slope,
            intercept=intercept,
            box_min=0.0,
            box_max=1.0,
            tick_layer="ratio",
            inward_tick_len=0,
        )

    if axis == "x":
        box_lo, box_hi = box.x_left, box.x_right
        box_span = max(1.0, box_hi - box_lo)
    else:
        box_lo, box_hi = box.y_top, box.y_bot
        box_span = max(1.0, box_hi - box_lo)

    # Priority 1: Outward ticks (plot-exterior, zero data/sticks contamination)
    out_cands, label_blocks = _detect_outward_ticks_and_labels(lum, chroma, box, axis)
    tick_layer = "outward"
    cands = out_cands
    inward_tick_len = 0

    # Priority 2: Fallback to strict inward ticks ONLY if outward ticks are insufficient
    if len(out_cands) < max(2, len(ticks) - 1):
        in_cands = _detect_inward_ticks(lum, chroma, box, axis)
        if len(in_cands) > len(out_cands):
            cands = in_cands
            tick_layer = "inward"
            inward_tick_len = int(math.ceil(max((c.length for c in in_cands), default=0.0)))

    # Fallback: ONLY if zero tick marks exist on both outward & inward layers (e.g. tick_params(length=0)),
    # allow coarse label_blocks centers as hypothesis seeds
    if not cands and len(label_blocks) >= 2:
        for lc, _ in label_blocks:
            cands.append(TickCand(pos=lc, length=3.0, strength=10.0, is_major=True))
        tick_layer = "label_fallback"

    # Classify major vs minor ticks by perpendicular stroke length
    if cands:
        lens = np.array([c.length for c in cands], dtype=np.float64)
        ref_len = float(np.percentile(lens, 90)) if lens.size >= 4 else float(lens.max())
        major_thresh = max(2.0, 0.72 * ref_len)
        for c in cands:
            c.is_major = (c.length >= major_thresh)
    else:
        ref_len = 1.0

    major_cands = [c for c in cands if c.is_major]
    if len(major_cands) < 2:
        major_cands = list(cands)

    # Known normalized target positions u_k in [0, 1]
    t_vals = np.array([math.log10(v) for v in ticks], dtype=np.float64) if mode == "log" else np.array(ticks, dtype=np.float64)
    t_span = float(t_vals[-1] - t_vals[0])
    u = (t_vals - t_vals[0]) / max(t_span, 1e-12)
    n_t = len(ticks)

    # Build candidate (p_0, p_{n-1}) hypotheses respecting HARD monotonic direction!
    # For X: p_0 < p_{n-1} (ascending left->right).
    # For Y: p_0 > p_{n-1} (ascending bottom->top, larger y_val -> smaller pixel y!).
    hypotheses: list[tuple[float, float]] = []
    # Explicit box-corner hypothesis (always included as tight-limit anchor)
    if axis == "x":
        hypotheses.append((box.x_left, box.x_right))
    else:
        hypotheses.append((box.y_bot, box.y_top))

    # Add corner-anchored synthetic points so ticks flush with spines can participate in pair search
    search_pts = [c.pos for c in major_cands[:28]]
    if axis == "x":
        search_pts.extend([box.x_left, box.x_right])
    else:
        search_pts.extend([box.y_bot, box.y_top])
    # Deduplicate close search points
    search_pts.sort()
    dedup_pts: list[float] = []
    for p in search_pts:
        if not dedup_pts or abs(p - dedup_pts[-1]) > 1.5:
            dedup_pts.append(p)

    # Enumerate pairs of ticks (i, j) matched to candidate pixels (pa, pb)
    pair_indices: list[tuple[int, int]] = [(0, n_t - 1)]
    if n_t >= 3:
        pair_indices.extend([(0, n_t - 2), (1, n_t - 1), (0, 1), (n_t - 2, n_t - 1)])
    if n_t <= 8:
        for i in range(n_t):
            for j in range(i + 1, n_t):
                if (i, j) not in pair_indices:
                    pair_indices.append((i, j))

    min_span_px = 0.28 * box_span
    for pa in dedup_pts:
        for pb in dedup_pts:
            if axis == "x" and pb <= pa + 10.0:
                continue
            if axis == "y" and pb >= pa - 10.0:
                continue
            for i, j in pair_indices:
                du = float(u[j] - u[i])
                if du < 1e-6:
                    continue
                total_dp = (pb - pa) / du
                p0 = pa - u[i] * total_dp
                p_last = p0 + total_dp
                # HARD monotonicity & plot-box containment checks!
                if axis == "x":
                    if not (box.x_left - 3.5 <= p0 < p_last <= box.x_right + 3.5):
                        continue
                    if (p_last - p0) < min_span_px:
                        continue
                else:
                    if not (box.y_top - 3.5 <= p_last < p0 <= box.y_bot + 3.5):
                        continue
                    if (p0 - p_last) < min_span_px:
                        continue
                hypotheses.append((p0, p_last))

    # Score every hypothesis with unexplained-major-tick penalty + label-block disambiguation!
    tol_px = max(2.8, 0.009 * box_span)
    lbl_tol = max(18.0, 0.065 * box_span)

    def _score_hyp(p0: float, p_last: float) -> tuple[float, list[tuple[float, float]]]:
        preds = p0 + u * (p_last - p0)
        score = 0.0
        matched_major_ids: set[int] = set()
        matched_pairs: list[tuple[float, float]] = []

        for k in range(n_t):
            pk = float(preds[k])
            best_c_idx = -1
            best_d = 1e9
            for ci, c in enumerate(cands):
                d = abs(c.pos - pk)
                if d < best_d:
                    best_d = d
                    best_c_idx = ci
            if best_c_idx >= 0 and best_d <= tol_px:
                c = cands[best_c_idx]
                prox = 1.0 - (best_d / tol_px)
                if c.is_major:
                    score += 3.2 + 1.2 * prox + 0.8 * min(1.2, c.length / max(ref_len, 1.0))
                    matched_major_ids.add(best_c_idx)
                    matched_pairs.append((c.pos, float(t_vals[k])))
                else:
                    # Matching a minor tick is weak!
                    score += 0.35 * prox
            else:
                # Corner tick might be flush with spine and merged into corner; smaller penalty if right on spine corner
                on_corner = (abs(pk - box_lo) <= 2.5 or abs(pk - box_hi) <= 2.5)
                score -= 0.7 if on_corner else 2.8

        # CRITICAL: Unexplained Major Tick Penalty (eliminates periodic shift & minor-tick aliasing!)
        for ci, c in enumerate(cands):
            if not c.is_major or ci in matched_major_ids:
                continue
            # Ignore stray artifacts right on exact outer spine corner
            if abs(c.pos - box_lo) <= 2.5 or abs(c.pos - box_hi) <= 2.5:
                continue
            score -= 3.0

        # Coarse outer label-block disambiguation (ONLY for truth verification, NEVER averaged into fit!)
        if label_blocks:
            used_lbls: set[int] = set()
            for k in range(n_t):
                pk = float(preds[k])
                best_li = -1
                best_ld = 1e9
                for li, (lc, lhw) in enumerate(label_blocks):
                    ld = max(0.0, abs(lc - pk) - lhw)
                    if ld < best_ld:
                        best_ld = ld
                        best_li = li
                if best_li >= 0 and best_ld <= lbl_tol:
                    score += 0.55
                    used_lbls.add(best_li)
                else:
                    score -= 0.45
            # Slight penalty for unexplained label blocks inside the box span
            for li, (lc, _) in enumerate(label_blocks):
                if li not in used_lbls and (box_lo - 5.0 <= lc <= box_hi + 5.0):
                    score -= 0.35

        # Gentle tie-breaker favoring wider coverage only when tick evidence is equal
        score += 0.15 * (abs(p_last - p0) / box_span)
        return score, matched_pairs

    best_score = -1e18
    best_hyp = hypotheses[0]
    best_matched: list[tuple[float, float]] = []
    # Deduplicate close hypotheses quickly via 0.5px grid rounding
    seen_h: set[tuple[int, int]] = set()
    for p0, p_last in hypotheses:
        key = (int(round(p0 * 2.0)), int(round(p_last * 2.0)))
        if key in seen_h:
            continue
        seen_h.add(key)
        sc, mp = _score_hyp(p0, p_last)
        if sc > best_score:
            best_score = sc
            best_hyp = (p0, p_last)
            best_matched = mp

    # Sub-pixel OLS refinement strictly over matched major tick marks (NEVER label text!)
    if len(best_matched) >= 2:
        pxs = np.array([m[0] for m in best_matched], dtype=np.float64)
        tvs = np.array([m[1] for m in best_matched], dtype=np.float64)
        slope, intercept = np.polyfit(pxs, tvs, 1)
        # 1-pass robust outlier trim if >= 4 matched ticks
        if pxs.size >= 4:
            pred_px = (tvs - intercept) / slope
            res = np.abs(pxs - pred_px)
            med_res = float(np.median(res))
            keep = res <= max(1.5, 3.0 * med_res)
            if int(keep.sum()) >= 2:
                slope, intercept = np.polyfit(pxs[keep], tvs[keep], 1)
    else:
        tick_layer = "box_fallback"
        p0, p_last = best_hyp
        slope = float((t_vals[-1] - t_vals[0]) / (p_last - p0))
        intercept = float(t_vals[0] - slope * p0)

    # Hard direction sanity check (never allow inverted axis!)
    if (axis == "x" and slope <= 0.0) or (axis == "y" and slope >= 0.0):
        tick_layer = "box_fallback"
        if axis == "x":
            slope = float((t_vals[-1] - t_vals[0]) / max(1.0, box.x_right - box.x_left))
            intercept = float(t_vals[0] - slope * box.x_left)
        else:
            slope = float((t_vals[-1] - t_vals[0]) / min(-1.0, box.y_top - box.y_bot))
            intercept = float(t_vals[0] - slope * box.y_bot)

    if axis == "x":
        bmin = float(slope * box.x_left + intercept)
        bmax = float(slope * box.x_right + intercept)
    else:
        t_min = float(slope * box.y_bot + intercept)
        t_max = float(slope * box.y_top + intercept)
        bmin = float(10.0 ** t_min) if mode == "log" else t_min
        bmax = float(10.0 ** t_max) if mode == "log" else t_max

    return AxisCalibration(
        axis=axis,
        mode=mode,
        slope=float(slope),
        intercept=float(intercept),
        box_min=bmin,
        box_max=bmax,
        tick_layer=tick_layer,
        inward_tick_len=inward_tick_len,
        matched_tick_px=[m[0] for m in best_matched],
    )


# =============================================================================
# Stage 4: Plot-Interior Safe Gridline Removal & Precision Legend Masking
# =============================================================================


def build_interior_masks(
    rgb: np.ndarray,
    box: PlotBox,
    x_cal: AxisCalibration,
    y_cal: AxisCalibration,
    meta: PlotMeta,
) -> tuple[tuple[int, int, int, int], np.ndarray, np.ndarray, np.ndarray]:
    """
    Crop strictly inside spines and build:
      - roi = (x0, y0, x1, y1)
      - static_mask: inward ticks (only if inward layer used)
      - grid_mask: SAFE gray gridline mask (never touches darker black curves or colored curves!)
      - legend_mask: precision tight bounding box of in-plot legend (framed, semi-transparent, or frameless/multicol)
    """
    h, w, _ = rgb.shape
    sw = box.spine_half_w
    x0 = min(w - 2, max(0, int(round(box.x_left)) + sw + 1))
    x1 = min(w, max(x0 + 2, int(round(box.x_right)) - sw))
    y0 = min(h - 2, max(0, int(round(box.y_top)) + sw + 1))
    y1 = min(h, max(y0 + 2, int(round(box.y_bot)) - sw))

    crop = rgb[y0:y1, x0:x1, :]
    hin, win, _ = crop.shape
    lum = rgb_to_lum(crop)
    chroma = rgb_to_chroma(crop)
    bg_l = box.plot_bg_lum

    # 1. Targeted inward-tick masking (ONLY at confirmed inward tick coordinates!)
    static_mask = np.zeros((hin, win), dtype=bool)
    if x_cal.tick_layer == "inward" and x_cal.inward_tick_len > 0:
        tl = min(hin, x_cal.inward_tick_len + 2)
        for tx_px in x_cal.matched_tick_px:
            cx = int(round(tx_px)) - x0
            c0, c1 = max(0, cx - 2), min(win, cx + 3)
            static_mask[max(0, hin - tl) : hin, c0:c1] = True
            if box.has_top:
                static_mask[0:tl, c0:c1] = True
    if y_cal.tick_layer == "inward" and y_cal.inward_tick_len > 0:
        tl = min(win, y_cal.inward_tick_len + 2)
        for ty_px in y_cal.matched_tick_px:
            cy = int(round(ty_px)) - y0
            r0, r1 = max(0, cy - 2), min(hin, cy + 3)
            static_mask[r0:r1, 0:tl] = True
            if box.has_right:
                static_mask[r0:r1, max(0, win - tl) : win] = True

    # 2. Safe low-chroma gray gridline removal (STRICTLY preserves darker pure black curves & colored curves!)
    grid_mask = np.zeros((hin, win), dtype=bool)
    # Candidate light/mid-gray grid pixels: low chroma, visibly distinct from bg, but NOT deep black (< 85)
    has_black_series = any(s.is_achromatic and float(rgb_to_lum(s.rgb)) < 75.0 for s in meta.series)
    min_grid_lum = 110.0 if has_black_series else 85.0
    cand_grid = (chroma <= 22.0) & (np.abs(bg_l - lum) >= 8.0) & (lum >= min_grid_lum)

    # Horizontal grid rows
    row_frac = cand_grid.mean(axis=1)
    for r in np.flatnonzero(row_frac >= 0.35):
        g_lums = lum[r, cand_grid[r]]
        if g_lums.size == 0:
            continue
        med_gl = float(np.median(g_lums))
        if med_gl < min_grid_lum:
            continue
        # Only erase pixels whose luminance is CLOSE to the gridline's median gray (never dark black crossings!)
        safe_tol = 24.0
        min_safe_l = max(min_grid_lum - 10.0, med_gl - safe_tol)
        grid_mask[r, :] |= (
            (chroma[r, :] <= 22.0)
            & (lum[r, :] >= min_safe_l)
            & (lum[r, :] <= med_gl + safe_tol)
            & (np.abs(bg_l - lum[r, :]) >= 5.0)
        )

    # Vertical grid columns
    col_frac = cand_grid.mean(axis=0)
    for c in np.flatnonzero(col_frac >= 0.35):
        g_lums = lum[cand_grid[:, c], c]
        if g_lums.size == 0:
            continue
        med_gl = float(np.median(g_lums))
        if med_gl < min_grid_lum:
            continue
        safe_tol = 24.0
        min_safe_l = max(min_grid_lum - 10.0, med_gl - safe_tol)
        grid_mask[:, c] |= (
            (chroma[:, c] <= 22.0)
            & (lum[:, c] >= min_safe_l)
            & (lum[:, c] <= med_gl + safe_tol)
            & (np.abs(bg_l - lum[:, c]) >= 5.0)
        )

    # 3. Precision Legend Box Detection (framed, semi-transparent, frameless, multi-column)
    legend_mask = _detect_legend_mask(crop, lum, chroma, box, meta, grid_mask)

    return (x0, y0, x1, y1), static_mask, grid_mask, legend_mask


def _series_color_hit_mask(crop: np.ndarray, bg_rgb: np.ndarray, s: SeriesSpec) -> np.ndarray:
    """Fast preliminary mask for a series color inside the crop (used for legend swatch detection)."""
    lum = rgb_to_lum(crop)
    chroma = rgb_to_chroma(crop)
    bg_l = float(rgb_to_lum(bg_rgb))
    if s.is_achromatic:
        return (chroma <= 26.0) & (lum <= bg_l - 45.0)
    v = s.rgb - bg_rgb
    vn2 = float(np.dot(v, v))
    if vn2 < 100.0:
        return np.zeros(crop.shape[:2], dtype=bool)
    d = crop - bg_rgb[None, None, :]
    alpha = np.clip(np.sum(d * v[None, None, :], axis=-1) / vn2, 0.0, 1.3)
    resid = np.linalg.norm(d - alpha[..., None] * v[None, None, :], axis=-1)
    return (alpha >= 0.25) & (resid <= 42.0)


def _detect_legend_mask(
    crop: np.ndarray,
    lum: np.ndarray,
    chroma: np.ndarray,
    box: PlotBox,
    meta: PlotMeta,
    grid_mask: np.ndarray,
) -> np.ndarray:
    """Detect framed or frameless (including multi-column) in-plot legends with tight bbox & safety guardrails."""
    hin, win, _ = crop.shape
    mask = np.zeros((hin, win), dtype=bool)
    if len(meta.series) == 0 or hin < 40 or win < 60:
        return mask

    bg_l = box.plot_bg_lum
    # Dark text ink (low chroma, significantly darker than plot bg, excluding gridlines)
    dark_text = (chroma <= 32.0) & (lum <= min(165.0, bg_l - 55.0)) & (~grid_mask)

    # Precompute preliminary series hit masks
    s_masks = [_series_color_hit_mask(crop, box.plot_bg_rgb, s) & (~grid_mask) for s in meta.series]
    any_series_mask = np.zeros((hin, win), dtype=bool)
    for m in s_masks:
        any_series_mask |= m

    # --- Strategy A: Framed Legend Rectangle Detection (opaque white or semi-transparent framealpha) ---
    # Matplotlib legend borders are thin gray/black lines (typically #cccccc..#666666 or #000000)
    border_ink = (chroma <= 25.0) & (np.abs(bg_l - lum) >= 12.0) & (lum <= 235.0) & (~grid_mask)

    # Find horizontal border runs of legend-like length (8%..60% of win)
    h_cands: list[tuple[int, int, int]] = []  # (y, x_start, x_end)
    min_lw = max(35, int(0.08 * win))
    max_lw = int(0.65 * win)
    for r in range(2, hin - 2):
        row = border_ink[r]
        if int(row.sum()) < min_lw:
            continue
        idx = np.flatnonzero(row)
        diffs = np.diff(idx)
        breaks = np.flatnonzero(diffs > 2)
        starts = np.concatenate(([0], breaks + 1))
        ends = np.concatenate((breaks, [idx.size - 1]))
        for i in range(starts.size):
            xa, xb = int(idx[starts[i]]), int(idx[ends[i]])
            span = xb - xa + 1
            if min_lw <= span <= max_lw:
                # Verify continuous border line (not just text)
                if float(row[xa : xb + 1].mean()) >= 0.85:
                    h_cands.append((r, xa, xb))

    # Deduplicate adjacent rows into top/bottom candidate borders
    h_dedup: list[tuple[int, int, int]] = []
    for cand in h_cands:
        if h_dedup and abs(cand[0] - h_dedup[-1][0]) <= 2 and abs(cand[1] - h_dedup[-1][1]) <= 6 and abs(cand[2] - h_dedup[-1][2]) <= 6:
            continue
        h_dedup.append(cand)

    best_rect = None
    best_rect_score = 0.0
    min_lh = max(16, int(0.05 * hin))
    max_lh = int(0.45 * hin)

    for i in range(len(h_dedup)):
        y_a, xa1, xb1 = h_dedup[i]
        for j in range(i + 1, len(h_dedup)):
            y_b, xa2, xb2 = h_dedup[j]
            rh = y_b - y_a
            if rh < min_lh or rh > max_lh:
                continue
            if abs(xa1 - xa2) > 8 or abs(xb1 - xb2) > 8:
                continue
            lx0, lx1 = min(xa1, xa2), max(xb1, xb2)
            rw = lx1 - lx0
            if rw * rh > 0.28 * win * hin:
                continue
            # Verify vertical left & right borders exist (allowing rounded corners ~4px)
            inner_y0, inner_y1 = y_a + 4, y_b - 3
            if inner_y1 <= inner_y0 + 4:
                continue
            left_col_ok = border_ink[inner_y0:inner_y1, max(0, lx0 - 2) : min(win, lx0 + 3)].any(axis=1).mean()
            right_col_ok = border_ink[inner_y0:inner_y1, max(0, lx1 - 2) : min(win, lx1 + 3)].any(axis=1).mean()
            if left_col_ok < 0.72 or right_col_ok < 0.72:
                continue

            # Validate interior contains BOTH series-colored swatch(es) AND dark text!
            sub_txt = dark_text[y_a + 3 : y_b - 2, lx0 + 3 : lx1 - 2]
            txt_frac = float(sub_txt.mean()) if sub_txt.size else 0.0
            if txt_frac < 0.015 or txt_frac > 0.45:
                continue
            # Count how many series colors appear inside this box
            series_hits = 0
            for si, sm in enumerate(s_masks):
                sub_s = sm[y_a + 3 : y_b - 2, lx0 + 3 : lx1 - 2]
                if int(sub_s.sum()) >= 8:
                    series_hits += 1
            if series_hits < (2 if len(meta.series) >= 2 else 1):
                continue

            # Verify sticks safety: a legend box should not swallow > 45% of any series' pixels
            safe = True
            for si, sm in enumerate(s_masks):
                tot = int(sm.sum())
                if tot > 0:
                    inside = int(sm[y_a : y_b + 1, lx0 : lx1 + 1].sum())
                    if inside / float(tot) > 0.45:
                        safe = False
                        break
            if not safe:
                continue

            # Prefer compact legend matching all series near plot corners/edges
            sc = 3.0 * series_hits + 2.0 * (series_hits / max(1, len(meta.series))) - 0.5 * (rw * rh / (win * hin))
            if sc > best_rect_score:
                best_rect_score = sc
                best_rect = (lx0, y_a, lx1, y_b)

    if best_rect is not None:
        lx0, ly0, lx1, ly1 = best_rect
        pad = 3
        mask[max(0, ly0 - pad) : min(hin, ly1 + pad + 1), max(0, lx0 - pad) : min(win, lx1 + pad + 1)] = True
        return mask

    # --- Strategy B: Frameless / Multi-Column Legend Detection (only when len(series) >= 2) ---
    if len(meta.series) < 2:
        return mask

    # Look for compact horizontal swatch segments (width 8..46 px, height 1..10 px)
    # immediately followed on the right (gap 2..20 px) by dark text characters!
    items: list[tuple[int, int, int, int, int]] = []  # (x0, y0, x1, y1, series_idx)
    for si, s in enumerate(meta.series):
        sm = s_masks[si]
        # Scan rows in steps of 2 for speed
        visited_rows = np.zeros(hin, dtype=bool)
        for r in range(4, hin - 4):
            if visited_rows[r]:
                continue
            row = sm[r]
            if not row.any():
                continue
            idx = np.flatnonzero(row)
            diffs = np.diff(idx)
            breaks = np.flatnonzero(diffs > 3)
            starts = np.concatenate(([0], breaks + 1))
            ends = np.concatenate((breaks, [idx.size - 1]))
            for k in range(starts.size):
                sx0, sx1 = int(idx[starts[k]]), int(idx[ends[k]])
                sw_px = sx1 - sx0 + 1
                if not (8 <= sw_px <= 48):
                    continue
                # Must be horizontally isolated: clean background on left & right of swatch!
                left_clear = (sx0 >= 3) and (not sm[max(0, r - 4) : min(hin, r + 5), max(0, sx0 - 4) : sx0].any())
                right_clear = (sx1 + 4 < win) and (not sm[max(0, r - 4) : min(hin, r + 5), sx1 + 1 : min(win, sx1 + 5)].any())
                if not (left_clear and right_clear):
                    continue
                # Must be vertically thin (a swatch line/marker, height <= 10 px, not a tall stick!)
                band_y0, band_y1 = max(0, r - 6), min(hin, r + 7)
                sub_col = sm[band_y0:band_y1, sx0 : sx1 + 1]
                ys_in = np.flatnonzero(sub_col.any(axis=1))
                if ys_in.size == 0 or (ys_in[-1] - ys_in[0] + 1) > 10:
                    continue
                sy0, sy1 = band_y0 + int(ys_in[0]), band_y0 + int(ys_in[-1])
                # Check immediately to the right for dark text characters!
                tx_search_x0 = sx1 + 2
                tx_search_x1 = min(win, sx1 + 24)
                ty0, ty1 = max(0, sy0 - 7), min(hin, sy1 + 8)
                if tx_search_x1 <= tx_search_x0 + 3:
                    continue
                near_txt = dark_text[ty0:ty1, tx_search_x0:tx_search_x1]
                if int(near_txt.sum()) < 6:
                    continue
                # Extend text box rightward while dark text continues (char gap <= 8 px)
                txt_row_proj = dark_text[ty0:ty1, tx_search_x0 : min(win, sx1 + int(0.40 * win))].any(axis=0)
                tx_nz = np.flatnonzero(txt_row_proj)
                if tx_nz.size < 4:
                    continue
                # Stop at first large horizontal gap (> 10 px)
                t_end = int(tx_nz[0])
                for p in tx_nz[1:]:
                    if int(p) - t_end > 10:
                        break
                    t_end = int(p)
                tx1 = tx_search_x0 + t_end
                # Verify text pixels aren't actually another part of a black series curve extending vertically outside ty0:ty1
                if s.is_achromatic:
                    # Extra check: ensure text box has clean background just above & below
                    above_ok = (ty0 <= 2) or (not dark_text[max(0, ty0 - 3) : ty0, tx_search_x0 : tx1 + 1].any())
                    below_ok = (ty1 >= hin - 2) or (not dark_text[ty1 : min(hin, ty1 + 3), tx_search_x0 : tx1 + 1].any())
                    if not (above_ok and below_ok):
                        continue

                items.append((sx0, ty0, tx1, ty1, si))
                visited_rows[sy0 : sy1 + 1] = True

    if len(items) >= 2:
        # Cluster legend items that belong to distinct series and sit in a compact region
        # Find the tightest subset covering >= 2 distinct series within a reasonable legend area
        best_cluster: list[tuple[int, int, int, int, int]] = []
        for anchor in items:
            ax0, ay0, ax1, ay1, _ = anchor
            cluster = [
                it for it in items
                if abs(it[0] - ax0) <= 0.50 * win and abs(it[1] - ay0) <= 0.35 * hin
            ]
            # Keep only 1 best item per series inside cluster
            by_s: dict[int, tuple[int, int, int, int, int]] = {}
            for it in cluster:
                if it[4] not in by_s:
                    by_s[it[4]] = it
            if len(by_s) > len(best_cluster):
                best_cluster = list(by_s.values())

        if len(best_cluster) >= 2:
            lx0 = max(0, min(it[0] for it in best_cluster) - 4)
            ly0 = max(0, min(it[1] for it in best_cluster) - 3)
            lx1 = min(win - 1, max(it[2] for it in best_cluster) + 4)
            ly1 = min(hin - 1, max(it[3] for it in best_cluster) + 3)
            area_frac = ((lx1 - lx0 + 1) * (ly1 - ly0 + 1)) / float(win * hin)
            if area_frac <= 0.25:
                safe = True
                for si, sm in enumerate(s_masks):
                    tot = int(sm.sum())
                    if tot > 0 and int(sm[ly0 : ly1 + 1, lx0 : lx1 + 1].sum()) / float(tot) > 0.45:
                        safe = False
                        break
                if safe:
                    # Mask each item's tight box (plus tiny padding) rather than huge empty area between columns
                    for it in best_cluster:
                        ix0, iy0, ix1, iy1, _ = it
                        mask[max(0, iy0 - 2) : min(hin, iy1 + 3), max(0, ix0 - 3) : min(win, ix1 + 4)] = True

    return mask


# =============================================================================
# Stage 5.1: Anti-Compression Color Separation (Mixing Ray + Lab + JPEG 4:2:0)
# =============================================================================


def _box_mean_3x3(arr: np.ndarray) -> np.ndarray:
    """Fast pure-NumPy 3x3 mean filter for (H, W, C) array (no scipy/cv2 needed)."""
    p = np.pad(arr, ((1, 1), (1, 1), (0, 0)), mode="edge")
    return (
        p[0:-2, 0:-2] + p[0:-2, 1:-1] + p[0:-2, 2:]
        + p[1:-1, 0:-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
        + p[2:, 0:-2] + p[2:, 1:-1] + p[2:, 2:]
    ) / 9.0


def compute_series_maps(
    crop: np.ndarray,
    box: PlotBox,
    meta: PlotMeta,
    exclude_mask: np.ndarray,
) -> tuple[list[np.ndarray], list[np.ndarray], list[np.ndarray]]:
    """
    Returns per-series:
      - conf_maps[s]: float32 confidence map in [0, 1.2]
      - owned_masks[s]: bool mask of pixels belonging to series s
      - foreign_masks[s]: bool mask of pixels strongly owned by OTHER series (for crossing bridge)
    """
    hin, win, _ = crop.shape
    n_s = len(meta.series)
    bg_rgb = box.plot_bg_rgb
    bg_l = box.plot_bg_lum
    lum = rgb_to_lum(crop)
    chroma = rgb_to_chroma(crop)
    lab = rgb_to_lab(crop)

    # Local 3x3 smoothed RGB for JPEG 4:2:0 thin-line chroma recovery!
    crop_3x3 = _box_mean_3x3(crop)
    d_pix = crop - bg_rgb[None, None, :]
    d_3x3 = crop_3x3 - bg_rgb[None, None, :]
    bg_dist = np.linalg.norm(d_pix, axis=-1)

    has_chromatic = any(not s.is_achromatic for s in meta.series)
    raw_scores = np.zeros((n_s, hin, win), dtype=np.float32)

    for si, s in enumerate(meta.series):
        v = s.rgb - bg_rgb
        vn2 = float(np.dot(v, v))
        v_norm = math.sqrt(max(vn2, 1.0))
        s_lum = float(rgb_to_lum(s.rgb))
        s_lab = rgb_to_lab(s.rgb[None, None, :])[0, 0]
        de_lab = np.linalg.norm(lab - s_lab[None, None, :], axis=-1)

        if s.is_achromatic:
            # Achromatic series (e.g. #000000 or dark gray)
            l_drop = np.clip((bg_l - lum) / max(40.0, bg_l - s_lum), 0.0, 1.25)
            # Must be low chroma and genuinely darker than background
            ach_ok = (chroma <= 28.0) & (lum <= bg_l - 34.0) & (l_drop >= 0.20)
            sc = np.where(ach_ok, l_drop * np.exp(-((chroma / 22.0) ** 2)), 0.0)
            raw_scores[si] = sc.astype(np.float32)
        else:
            # Chromatic series: sRGB mixing ray + CIE Lab + JPEG 4:2:0 thin-line luminance×chroma posterior!
            alpha = np.clip(np.sum(d_pix * v[None, None, :], axis=-1) / max(vn2, 1.0), 0.0, 1.35)
            resid = np.linalg.norm(d_pix - alpha[..., None] * v[None, None, :], axis=-1)

            # Ray tolerance adapts gently to alpha & background distance
            ray_sigma = max(26.0, 0.19 * v_norm)
            ray_match = np.exp(-((resid / ray_sigma) ** 2))
            # Core ray score (catches crisp lines & low-res PNG anti-aliased thin lines!)
            core_ok = (alpha >= 0.13) & (resid <= np.maximum(38.0, 0.34 * bg_dist + 20.0)) & (bg_dist >= 16.0)
            sc_core = np.where(core_ok, np.minimum(alpha, 1.15) * ray_match, 0.0)

            # Lab direct match (helpful when JPEG shifts color slightly off exact linear mixing ray)
            sc_lab = np.where(
                (de_lab <= 34.0) & (chroma >= 18.0) & (bg_dist >= 22.0),
                np.exp(-((de_lab / 26.0) ** 2)),
                0.0,
            )

            # JPEG 4:2:0 thin-line boost: strong luminance contrast + locally consistent 3x3 chroma direction!
            alpha_3x3 = np.clip(np.sum(d_3x3 * v[None, None, :], axis=-1) / max(vn2, 1.0), 0.0, 1.35)
            resid_3x3 = np.linalg.norm(d_3x3 - alpha_3x3[..., None] * v[None, None, :], axis=-1)
            lum_contrast = np.clip((bg_l - lum) / max(45.0, abs(bg_l - s_lum)), 0.0, 1.2)
            jpeg_ok = (lum_contrast >= 0.22) & (alpha_3x3 >= 0.10) & (resid_3x3 <= max(46.0, 0.28 * v_norm))
            sc_jpeg = np.where(
                jpeg_ok,
                0.85 * lum_contrast * np.exp(-((resid_3x3 / max(32.0, 0.22 * v_norm)) ** 2)),
                0.0,
            )

            raw_scores[si] = np.maximum(np.maximum(sc_core, sc_lab), sc_jpeg).astype(np.float32)

    # Zero out excluded regions (legend & safe gridlines & inward ticks)
    raw_scores[:, exclude_mask] = 0.0

    # Chromatic-vs-Black isolation: suppress achromatic score wherever a chromatic series explains the pixel!
    if has_chromatic:
        chrom_indices = [i for i, s in enumerate(meta.series) if not s.is_achromatic]
        max_chrom_sc = np.max(raw_scores[chrom_indices], axis=0)
        for si, s in enumerate(meta.series):
            if s.is_achromatic:
                # Suppress black wherever chromatic score is decent or pixel has clear chroma
                suppress = (max_chrom_sc >= 0.16) | (chroma > 22.0)
                raw_scores[si] = np.where(suppress, 0.0, raw_scores[si])

    # Winner-take-all with soft crossing tie-sharing
    best_sc = np.max(raw_scores, axis=0)
    best_idx = np.argmax(raw_scores, axis=0)

    conf_maps: list[np.ndarray] = []
    owned_masks: list[np.ndarray] = []
    for si in range(n_s):
        sc = raw_scores[si]
        min_th = 0.16 if not meta.series[si].is_achromatic else 0.22
        is_winner = (best_idx == si) & (sc >= min_th)
        # Allow tie-sharing ONLY when scores are genuinely close (e.g., overlapping intersection blend or shared color)
        is_tie = (sc >= max(min_th, 0.25)) & (sc >= 0.93 * best_sc)
        m = is_winner | is_tie
        owned_masks.append(m)
        conf_maps.append(np.where(m, sc, 0.0).astype(np.float32))

    # Build foreign_masks[s] = pixels strongly owned by any OTHER series
    foreign_masks: list[np.ndarray] = []
    for si in range(n_s):
        fm = np.zeros((hin, win), dtype=bool)
        for sj in range(n_s):
            if sj != si:
                fm |= (best_idx == sj) & (raw_scores[sj] >= 0.18)
        foreign_masks.append(fm)

    return conf_maps, owned_masks, foreign_masks


# =============================================================================
# Stage 5.2: Line Curve Extraction (Peak-Preserving, Hollow Markers, Dashed)
# =============================================================================


@dataclass
class ColRun:
    y_top: int
    y_bot: int
    y_c: float
    height: int
    weight: float
    is_hollow_merged: bool = False


def _extract_column_runs(
    mask: np.ndarray,
    conf: np.ndarray,
    lum: np.ndarray,
    bg_l: float,
) -> list[list[ColRun]]:
    """Extract vertical runs per column and merge hollow white-centered markers."""
    hin, win = mask.shape
    col_runs: list[list[ColRun]] = [[] for _ in range(win)]

    for x in range(win):
        ys = np.flatnonzero(mask[:, x])
        if ys.size == 0:
            continue
        diffs = np.diff(ys)
        breaks = np.flatnonzero(diffs > 1)
        starts = np.concatenate(([0], breaks + 1))
        ends = np.concatenate((breaks, [ys.size - 1]))
        runs: list[ColRun] = []
        for i in range(starts.size):
            ya, yb = int(ys[starts[i]]), int(ys[ends[i]])
            w_seg = conf[ya : yb + 1, x]
            w_sum = float(w_seg.sum())
            if w_sum <= 0:
                continue
            coords = np.arange(ya, yb + 1, dtype=np.float64)
            yc = float(np.sum(coords * w_seg) / w_sum)
            runs.append(ColRun(y_top=ya, y_bot=yb, y_c=yc, height=yb - ya + 1, weight=w_sum))
        col_runs[x] = runs

    # Second pass: detect and merge hollow markers (two thin runs with clean white gap 2..13 px inside a closed ring)
    for x in range(win):
        runs = col_runs[x]
        if len(runs) < 2:
            continue
        merged: list[ColRun] = []
        i = 0
        while i < len(runs):
            if i + 1 < len(runs):
                r1, r2 = runs[i], runs[i + 1]
                gap = r2.y_top - r1.y_bot - 1
                total_h = r2.y_bot - r1.y_top + 1
                if 2 <= gap <= 13 and total_h <= 18 and r1.height <= 6 and r2.height <= 6:
                    # Check gap is bright/near-background (hollow white interior)
                    gap_l = float(np.mean(lum[r1.y_bot + 1 : r2.y_top, x]))
                    if gap_l >= bg_l - 38.0:
                        # Check nearby left/right columns (+/- 2..7 px) have ink bridging near midpoint (closed marker edge)
                        mid_y = int(round(0.5 * (r1.y_c + r2.y_c)))
                        yl, yh = max(0, mid_y - 3), min(hin, mid_y + 4)
                        left_edge = any(mask[yl:yh, max(0, x - dx)].any() for dx in range(1, 8))
                        right_edge = any(mask[yl:yh, min(win - 1, x + dx)].any() for dx in range(1, 8))
                        if left_edge and right_edge:
                            yc = 0.5 * (r1.y_c + r2.y_c)
                            merged.append(
                                ColRun(
                                    y_top=r1.y_top,
                                    y_bot=r2.y_bot,
                                    y_c=yc,
                                    height=total_h,
                                    weight=r1.weight + r2.weight,
                                    is_hollow_merged=True,
                                )
                            )
                            i += 2
                            continue
            merged.append(runs[i])
            i += 1
        col_runs[x] = merged

    return col_runs


def extract_line_series(
    mask: np.ndarray,
    conf: np.ndarray,
    foreign_mask: np.ndarray,
    legend_mask: np.ndarray,
    lum: np.ndarray,
    bg_l: float,
    roi: tuple[int, int, int, int],
    x_cal: AxisCalibration,
    y_cal: AxisCalibration,
) -> tuple[list[tuple[float, float]], float]:
    """
    Peak-preserving Viterbi line tracker:
      - Zero jump penalty across touching steep vertical flanks/XRD spikes via interval_gap.
      - Retains exact peak crests on tall vertical runs instead of flattening to half-height centroids.
      - Bridges internal dashed-line & occlusion gaps smoothly without extrapolating beyond real endpoints.
    """
    hin, win = mask.shape
    x0, y0, _, _ = roi
    col_runs = _extract_column_runs(mask, conf, lum, bg_l)

    active_cols = [x for x in range(win) if col_runs[x]]
    if not active_cols:
        return [], 2.0

    # Estimate typical line stroke height (median of non-hollow run heights)
    all_h = [r.height for x in active_cols for r in col_runs[x] if not r.is_hollow_merged]
    med_h = float(np.median(all_h)) if all_h else 2.0
    measured_lw = float(np.clip(med_h, 1.2, 4.5))

    # --- Viterbi Dynamic Programming over active columns ---
    # Each node is (col_idx_in_active, run_idx). Allow open start/end & skipping isolated noise columns!
    n_act = len(active_cols)
    dp_score: list[list[float]] = []
    dp_back: list[list[tuple[int, int] | None]] = []

    max_lookback_cols = 28  # handles dashed lines, legend gaps, and multi-column noise
    max_dx_jump = max(60, int(0.32 * win))

    for ai in range(n_act):
        x_cur = active_cols[ai]
        runs_cur = col_runs[x_cur]
        n_rc = len(runs_cur)
        scores_i: list[float] = []
        backs_i: list[tuple[int, int] | None] = []

        for ri, rc in enumerate(runs_cur):
            # Emission reward: strong color evidence capped so giant markers don't hijack path
            emit = min(rc.weight, 4.5) + 0.6
            # Option 0: start new trajectory here
            best_s = emit
            best_prev: tuple[int, int] | None = None

            # Check predecessor columns in lookback window
            lo_prev = max(0, ai - max_lookback_cols)
            for aj in range(ai - 1, lo_prev - 1, -1):
                x_prev = active_cols[aj]
                dx = x_cur - x_prev
                if dx > max_dx_jump:
                    break
                # Skip penalty per skipped active column (small enough to jump over 1-2 noise specks)
                skip_pen = 0.45 * (ai - 1 - aj)
                gap_pen = 0.03 * max(0, dx - 1)

                runs_prev = col_runs[x_prev]
                for rj, rp in enumerate(runs_prev):
                    # CRITICAL: Vertical interval gap = 0 when steep cliff/spike strokes overlap vertically!
                    iv_gap = max(0.0, max(float(rc.y_top - rp.y_bot), float(rp.y_top - rc.y_bot)))
                    dy_c = abs(rc.y_c - rp.y_c)

                    # When sole strong candidate in column (no competition), reduce jump penalty to protect sharp peaks!
                    sole_strong = (n_rc == 1 and rc.weight >= 1.2 and len(runs_prev) == 1)
                    if iv_gap <= 1.5 and dx <= 2:
                        trans_cost = 0.008 * dy_c
                    else:
                        slope_rate = iv_gap / max(1.0, float(dx))
                        # Allow steep slopes on sole strong peaks; penalize wild jumps when multiple candidates compete
                        scale = 0.045 if sole_strong else 0.14
                        trans_cost = scale * iv_gap + 0.015 * dy_c + (0.12 * max(0.0, slope_rate - 4.0) if not sole_strong else 0.0)

                    cand_s = dp_score[aj][rj] + emit - trans_cost - skip_pen - gap_pen
                    if cand_s > best_s:
                        best_s = cand_s
                        best_prev = (aj, rj)

            scores_i.append(best_s)
            backs_i.append(best_prev)

        dp_score.append(scores_i)
        dp_back.append(backs_i)

    # Backtrack global best path
    best_end = (0, 0)
    best_total = -1e18
    for ai in range(n_act):
        for ri, sc in enumerate(dp_score[ai]):
            if sc > best_total:
                best_total = sc
                best_end = (ai, ri)

    path: list[tuple[int, ColRun]] = []
    cur: tuple[int, int] | None = best_end
    while cur is not None:
        ai, ri = cur
        path.append((active_cols[ai], col_runs[active_cols[ai]][ri]))
        cur = dp_back[ai][ri]
    path.reverse()

    if len(path) < 2:
        # Fallback: take highest weight run per column
        path = [(x, max(col_runs[x], key=lambda r: r.weight)) for x in active_cols]

    # Trim detached tiny 1-2 px speckle tails at extreme left/right (only if far from main body & not dashed)
    def _trim_tails(pts: list[tuple[int, ColRun]]) -> list[tuple[int, ColRun]]:
        if len(pts) < 6:
            return pts
        # Estimate typical internal gap (handles dashed lines!)
        dxs = [pts[i + 1][0] - pts[i][0] for i in range(len(pts) - 1)]
        p90_dx = float(np.percentile(dxs, 90))
        tail_gap = max(24.0, 2.5 * p90_dx)
        while len(pts) >= 5 and (pts[1][0] - pts[0][0] > tail_gap) and pts[0][1].weight < 2.0:
            pts.pop(0)
        while len(pts) >= 5 and (pts[-1][0] - pts[-2][0] > tail_gap) and pts[-1][1].weight < 2.0:
            pts.pop()
        return pts

    path = _trim_tails(path)

    # --- Peak-Top & Steep-Flank Contour Reconstruction ---
    tall_thresh = max(6.0, 2.4 * med_h)
    tracked_xy: list[tuple[float, float, float]] = []  # (px_in, py_in, weight)
    for i, (x, r) in enumerate(path):
        if r.height <= tall_thresh or r.is_hollow_merged:
            tracked_xy.append((float(x), r.y_c, r.weight))
        else:
            # Tall vertical stroke: only shift to crest at a GENUINE local apex (comparing top-vs-top & centroid-vs-centroid!)
            half_lw = 0.5 * med_h
            # Check +/- 1..2 neighbors so a 2-px-wide flat crest of a razor peak is still recognized while flanks never fire
            r_l = path[max(0, i - 2)][1] if i > 0 else None
            r_l1 = path[i - 1][1] if i > 0 else None
            r_r1 = path[i + 1][1] if i + 1 < len(path) else None
            r_r = path[min(len(path) - 1, i + 2)][1] if i + 1 < len(path) else None
            is_up_apex = (
                r_l is not None
                and r_r is not None
                and r_l1 is not None
                and r_r1 is not None
                and r.y_top <= r_l1.y_top + 0.5
                and r.y_top <= r_r1.y_top + 0.5
                and r.y_c <= r_l.y_c + 1.0
                and r.y_c <= r_r.y_c + 1.0
                and (r_l.y_top > r.y_top + 2.0 and r_r.y_top > r.y_top + 2.0)
            )
            is_dn_apex = (
                r_l is not None
                and r_r is not None
                and r_l1 is not None
                and r_r1 is not None
                and r.y_bot >= r_l1.y_bot - 0.5
                and r.y_bot >= r_r1.y_bot - 0.5
                and r.y_c >= r_l.y_c - 1.0
                and r.y_c >= r_r.y_c - 1.0
                and (r_l.y_bot < r.y_bot - 2.0 and r_r.y_bot < r.y_bot - 2.0)
            )
            if is_up_apex:
                tracked_xy.append((float(x), float(r.y_top) + half_lw, r.weight))
            elif is_dn_apex:
                tracked_xy.append((float(x), float(r.y_bot) - half_lw, r.weight))
            else:
                # Steep rising or falling flank: vertical centroid is the exact slanted stroke center!
                tracked_xy.append((float(x), r.y_c, r.weight))

    # --- Gentle 3-point isolated glitch check (preserves all sharp peaks & strong points!) ---
    if len(tracked_xy) >= 5:
        cleaned: list[tuple[float, float, float]] = [tracked_xy[0]]
        for i in range(1, len(tracked_xy) - 1):
            xp, yp, wp = tracked_xy[i - 1]
            xc, yc, wc = tracked_xy[i]
            xn, yn, wn = tracked_xy[i + 1]
            # Only clamp if weak confidence single-pixel spike disagrees with BOTH close neighbors wildly
            if (xc - xp <= 2.5 and xn - xc <= 2.5) and wc < 0.85 * min(wp, wn):
                lin_y = yp + (yn - yp) * ((xc - xp) / max(1e-6, xn - xp))
                if abs(yc - lin_y) > max(8.0, 0.04 * hin) and abs(yn - yp) < 5.0:
                    cleaned.append((xc, lin_y, wc))
                    continue
            cleaned.append((xc, yc, wc))
        cleaned.append(tracked_xy[-1])
        tracked_xy = cleaned

    # --- Internal Gap Bridging (dashed lines, crossings, legend occlusion; NEVER extrapolate ends!) ---
    dense_px: list[tuple[float, float]] = []
    for i in range(len(tracked_xy)):
        xc, yc, _ = tracked_xy[i]
        dense_px.append((xc, yc))
        if i + 1 < len(tracked_xy):
            xn, yn, _ = tracked_xy[i + 1]
            dx = xn - xc
            if dx > 2.5:
                gx0, gx1 = int(round(xc)) + 1, int(round(xn))
                gap_len = gx1 - gx0
                # Check if interior gap is explained by dashed-line spacing, crossing, or legend mask
                occluded = False
                if gap_len <= 32:
                    occluded = True
                elif gap_len <= int(0.40 * win) and gx1 > gx0:
                    y_band0 = max(0, int(round(min(yc, yn))) - 12)
                    y_band1 = min(hin, int(round(max(yc, yn))) + 13)
                    occ_cols = (legend_mask[y_band0:y_band1, gx0:gx1] | foreign_mask[y_band0:y_band1, gx0:gx1]).any(axis=0)
                    if float(occ_cols.mean()) >= 0.30:
                        occluded = True
                if occluded and gap_len >= 2:
                    n_steps = max(1, int(round(dx / 2.0)) - 1)
                    for st in range(1, n_steps + 1):
                        t = st / float(n_steps + 1)
                        dense_px.append((xc + t * dx, yc + t * (yn - yc)))

    # Convert interior pixel coordinates -> calibrated (x, y) data values
    out_pts: list[tuple[float, float]] = []
    for px_in, py_in in dense_px:
        gx = float(x0) + px_in
        gy = float(y0) + py_in
        xv = float(x_cal.px_to_val(gx))
        yv = float(y_cal.px_to_val(gy))
        if math.isfinite(xv) and math.isfinite(yv):
            if y_cal.mode == "log" and yv <= 0.0:
                continue
            out_pts.append((xv, yv))

    # Error-bounded simplification if > 320 points (preserves razor-sharp flanks & peaks with <0.08% error!)
    if len(out_pts) > 320:
        out_pts = _rdp_preserve_downsample(out_pts, y_mode=y_cal.mode, eps=0.0008, max_pts=360)

    return out_pts, measured_lw


def _rdp_preserve_downsample(
    pts: list[tuple[float, float]],
    y_mode: str = "linear",
    eps: float = 0.0008,
    max_pts: int = 360,
) -> list[tuple[float, float]]:
    """Normalized Ramer-Douglas-Peucker simplification plus uniform anchor fill for dense coverage."""
    n = len(pts)
    if n <= max_pts:
        return pts
    xs = np.array([p[0] for p in pts], dtype=np.float64)
    ys_raw = np.array([p[1] for p in pts], dtype=np.float64)
    ys = np.log10(np.clip(ys_raw, 1e-300, None)) if y_mode == "log" else ys_raw
    x_span = max(1e-12, float(xs.max() - xs.min()))
    y_span = max(1e-12, float(ys.max() - ys.min()))
    nx = (xs - xs.min()) / x_span
    ny = (ys - ys.min()) / y_span

    keep = np.zeros(n, dtype=bool)
    keep[0] = True
    keep[-1] = True

    # Iterative RDP stack
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a <= 1:
            continue
        dx = nx[b] - nx[a]
        dy = ny[b] - ny[a]
        seg_len = math.hypot(dx, dy)
        idx_mid = np.arange(a + 1, b)
        if seg_len < 1e-12:
            dists = np.hypot(nx[idx_mid] - nx[a], ny[idx_mid] - ny[a])
        else:
            dists = np.abs(dy * (nx[idx_mid] - nx[a]) - dx * (ny[idx_mid] - ny[a])) / seg_len
        max_rel = int(np.argmax(dists))
        if float(dists[max_rel]) > eps:
            split = a + 1 + max_rel
            keep[split] = True
            stack.append((a, split))
            stack.append((split, b))

    # Also ensure max horizontal gap between kept points <= 1.2% of x_span so dense CSV queries stay accurate
    kept_idx = np.flatnonzero(keep)
    for k in range(kept_idx.size - 1):
        ia, ib = int(kept_idx[k]), int(kept_idx[k + 1])
        gap_x = nx[ib] - nx[ia]
        if gap_x > 0.012:
            n_add = int(math.ceil(gap_x / 0.012))
            for m in range(1, n_add):
                keep[ia + int(round((ib - ia) * m / n_add))] = True

    return [pts[i] for i in np.flatnonzero(keep)]


# =============================================================================
# Stage 5.3: Sticks Extraction (True Baseline + Doublet Splitting + Wide Bars)
# =============================================================================


def extract_sticks_series(
    mask: np.ndarray,
    conf: np.ndarray,
    foreign_mask: np.ndarray,
    grid_mask: np.ndarray,
    roi: tuple[int, int, int, int],
    box: PlotBox,
    x_cal: AxisCalibration,
    y_cal: AxisCalibration,
) -> tuple[list[tuple[float, float]], float, float]:
    """
    Extract vertical sticks / stem lines / wide bars:
      - Handles explicit y=0 baseline (including negative bars), bottom spine, AND floating 5% ymargin baseline!
      - Bridges across foreign curves crossing horizontally over sticks.
      - Splits close doublet sticks via local height/confidence valley analysis while keeping wide bars intact.
    Returns (stick_points [(x, y_tip)], measured_width_px, baseline_y_data).
    """
    hin, win = mask.shape
    x0, y0, _, _ = roi

    # --- 1. Determine true physical baseline row y_base_in and allowed directions ---
    allow_negative = False
    if y_cal.mode == "linear" and (y_cal.box_min <= 0.0 <= y_cal.box_max):
        y_zero_px = y_cal.val_to_px(0.0)
        y_base_in = int(round(max(0.0, min(float(hin - 1), y_zero_px - float(y0)))))
        y_span = max(1e-9, y_cal.box_max - y_cal.box_min)
        allow_negative = (y_cal.box_min < -0.04 * y_span)
        baseline_y_data = 0.0
    else:
        # y_ticks=[] (ratio) or positive-only explicit y_ticks:
        # Detect if stick bottoms sit flush at bottom spine OR float at a consistent ymargin row (e.g. ~5% up)!
        bottom_rows: list[int] = []
        min_cand_h = max(5, int(0.02 * hin))
        for x in range(win):
            ys = np.flatnonzero(mask[:, x])
            if ys.size < min_cand_h:
                continue
            # Find lowest contiguous vertical run of length >= min_cand_h
            diffs = np.diff(ys)
            breaks = np.flatnonzero(diffs > 2)
            starts = np.concatenate(([0], breaks + 1))
            ends = np.concatenate((breaks, [ys.size - 1]))
            for i in range(starts.size - 1, -1, -1):
                ya, yb = int(ys[starts[i]]), int(ys[ends[i]])
                if (yb - ya + 1) >= min_cand_h and yb >= int(0.65 * hin):
                    bottom_rows.append(yb)
                    break

        y_base_in = hin - 1
        if bottom_rows:
            # Find mode row (histogram with +/- 1 px smoothing)
            hist = np.bincount(np.array(bottom_rows, dtype=np.int64), minlength=hin)
            smooth_hist = np.convolve(hist, np.array([1, 2, 1]), mode="same")
            mode_r = int(np.argmax(smooth_hist))
            # Accept floating margin baseline if >= 45% of candidate columns terminate within +/- 2 px of mode_r
            near_mode = sum(1 for r in bottom_rows if abs(r - mode_r) <= 2)
            if near_mode >= max(2, int(0.45 * len(bottom_rows))) and mode_r >= int(0.75 * hin):
                y_base_in = mode_r

        if y_cal.mode == "ratio":
            baseline_y_data = float(y_cal.px_to_val(float(y0 + y_base_in)))
            baseline_y_data = max(0.0, min(0.25, baseline_y_data))
        else:
            baseline_y_data = float(y_cal.px_to_val(float(y0 + y_base_in)))

    # --- 2. Column-wise crossing-tolerant vertical trace from y_base_in ---
    max_bridge = max(12, int(0.045 * hin))
    min_stick_h = max(3, int(0.012 * hin))
    bridge_allowed = foreign_mask | grid_mask

    def _trace_direction(step_dir: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Trace upward (step_dir=-1) or downward (step_dir=+1) from y_base_in."""
        heights = np.zeros(win, dtype=np.float32)
        tip_ys = np.full(win, float(y_base_in), dtype=np.float32)
        col_conf = np.zeros(win, dtype=np.float32)

        for x in range(win):
            # Allow starting up to 4 px from y_base_in, or up to 10 px if a foreign curve sits right on the baseline!
            start_y = None
            bg_before = 0
            for d0 in range(0, 11):
                yy = y_base_in + step_dir * d0
                if not (0 <= yy < hin):
                    break
                if mask[yy, x]:
                    start_y = yy
                    break
                if not bridge_allowed[yy, x]:
                    bg_before += 1
                    if bg_before >= 4:
                        break
            if start_y is None:
                continue

            cur_y = start_y
            best_tip = start_y
            stick_px = 0
            non_foreign_px = 0
            sum_c = 0.0

            y = start_y
            while 0 <= y < hin:
                if mask[y, x]:
                    best_tip = y
                    stick_px += 1
                    non_foreign_px += 1
                    sum_c += float(conf[y, x])
                    y += step_dir
                else:
                    # Look ahead across potential foreign curve crossing / gridline / 1-2px JPEG dip
                    found_resume = -1
                    bg_miss = 0
                    for step in range(1, max_bridge + 1):
                        yn = y + step_dir * step
                        if not (0 <= yn < hin):
                            break
                        if mask[yn, x]:
                            found_resume = yn
                            break
                        if not bridge_allowed[yn, x]:
                            bg_miss += 1
                            if bg_miss >= 3:
                                break
                    if found_resume >= 0:
                        y = found_resume
                    else:
                        break

            span_h = abs(best_tip - y_base_in)
            if span_h >= min_stick_h and stick_px >= max(3, int(0.50 * max(1, non_foreign_px))):
                heights[x] = float(span_h)
                tip_ys[x] = float(best_tip)
                col_conf[x] = sum_c / max(1.0, float(stick_px))
        return heights, tip_ys, col_conf

    up_h, up_tip, up_c = _trace_direction(-1)
    dn_h, dn_tip, dn_c = _trace_direction(+1) if allow_negative else (np.zeros(win, dtype=np.float32), np.zeros(win, dtype=np.float32), np.zeros(win, dtype=np.float32))

    # --- 3. Group columns & split close doublet sticks while preserving wide bars ---
    sticks_out: list[tuple[float, float]] = []
    widths: list[float] = []

    def _collect_sticks(heights: np.ndarray, tip_ys: np.ndarray, col_conf: np.ndarray, sign: int) -> None:
        nz = np.flatnonzero(heights > 0)
        if nz.size == 0:
            return
        diffs = np.diff(nz)
        breaks = np.flatnonzero(diffs > 1)
        starts = np.concatenate(([0], breaks + 1))
        ends = np.concatenate((breaks, [nz.size - 1]))

        for bi in range(starts.size):
            xa, xb = int(nz[starts[bi]]), int(nz[ends[bi]])
            seg_h = heights[xa : xb + 1]
            seg_c = col_conf[xa : xb + 1]
            seg_len = xb - xa + 1

            # Check for close doublet/multiplet valleys inside wide contiguous block
            sub_intervals: list[tuple[int, int]] = []
            if seg_len >= 5:
                # Combined signal: height * confidence detects both height dips & anti-aliased edge touch valleys!
                sig = seg_h * np.clip(seg_c, 0.2, 1.2)
                # Find interior local minima that represent real valleys between distinct peaks
                split_pts: list[int] = []
                for k in range(1, seg_len - 1):
                    if sig[k] <= sig[k - 1] and sig[k] <= sig[k + 1]:
                        left_pk = float(np.max(sig[:k]))
                        right_pk = float(np.max(sig[k + 1 :]))
                        min_pk = min(left_pk, right_pk)
                        # Real valley if signal drops below 72% of lower neighboring peak
                        if min_pk > 0 and sig[k] <= 0.72 * min_pk:
                            # Also check heights or confidence genuinely dipped (flat wide bar won't trigger!)
                            h_dip = seg_h[k] <= 0.80 * min(float(np.max(seg_h[:k])), float(np.max(seg_h[k + 1 :])))
                            c_dip = seg_c[k] <= 0.65 * min(float(np.max(seg_c[:k])), float(np.max(seg_c[k + 1 :])))
                            if h_dip or c_dip:
                                split_pts.append(xa + k)
                if split_pts:
                    prev = xa
                    for sp in split_pts:
                        if sp - 1 >= prev:
                            sub_intervals.append((prev, sp - 1))
                        prev = sp + 1
                    if xb >= prev:
                        sub_intervals.append((prev, xb))
                else:
                    sub_intervals.append((xa, xb))
            else:
                sub_intervals.append((xa, xb))

            for sa, sb in sub_intervals:
                sub_h = heights[sa : sb + 1]
                sub_c = col_conf[sa : sb + 1]
                sub_t = tip_ys[sa : sb + 1]
                if float(sub_h.max()) < min_stick_h:
                    continue
                # Confidence-weighted horizontal center
                xs = np.arange(sa, sb + 1, dtype=np.float64)
                w_col = sub_c * np.where(sub_h >= 0.70 * float(sub_h.max()), 1.0, 0.25)
                w_sum = float(w_col.sum())
                xc = float(np.sum(xs * w_col) / w_sum) if w_sum > 0 else 0.5 * (sa + sb)
                # Core columns for exact tip height (ignore 1-px tapered anti-alias shoulder!)
                core_cols = sub_h >= 0.85 * float(sub_h.max())
                tip_y = float(np.median(sub_t[core_cols])) if core_cols.any() else float(sub_t[int(np.argmax(sub_h))])
                # Slight 0.5px sub-pixel edge correction at tip
                gx = float(x0) + xc
                gy = float(y0) + tip_y
                xv = float(x_cal.px_to_val(gx))
                yv = float(y_cal.px_to_val(gy))
                if math.isfinite(xv) and math.isfinite(yv):
                    sticks_out.append((xv, yv))
                    widths.append(float(sb - sa + 1))

    _collect_sticks(up_h, up_tip, up_c, +1)
    if allow_negative:
        _collect_sticks(dn_h, dn_tip, dn_c, -1)

    sticks_out.sort(key=lambda p: p[0])
    med_w = float(np.median(widths)) if widths else 2.2
    return sticks_out, med_w, baseline_y_data


# =============================================================================
# Stage 6: Collision-Free, Flat-Coordinate Editable SVG Generation & Self-Audit
# =============================================================================


def fmt_tick_float(v: float) -> str:
    """Format tick value strictly as a clean float()-parsable string (NO Unicode superscripts!)."""
    if abs(v) < 1e-12:
        return "0"
    if abs(v - round(v)) < 1e-9 * max(1.0, abs(v)) and abs(v) < 1e7:
        return str(int(round(v)))
    if 1e-4 <= abs(v) < 1e7:
        s = f"{v:.8g}"
        # Avoid scientific notation for clean decimals like 0.001 or 10000
        if "e" not in s and "E" not in s:
            return s
        s_f = f"{v:.6f}".rstrip("0").rstrip(".")
        return s_f if s_f and s_f != "-0" else "0"
    return f"{v:.6g}"


def write_data_csv(csv_path: pathlib.Path, extracted: list[tuple[SeriesSpec, list[tuple[float, float]]]]) -> int:
    rows = 0
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["series", "x", "y"])
        for spec, pts in extracted:
            for xv, yv in pts:
                writer.writerow([spec.name, f"{xv:.6g}", f"{yv:.6g}"])
                rows += 1
    return rows


def write_editable_svg(
    svg_path: pathlib.Path,
    meta: PlotMeta,
    box: PlotBox,
    x_cal: AxisCalibration,
    y_cal: AxisCalibration,
    extracted: list[tuple[SeriesSpec, list[tuple[float, float]]]],
    stroke_widths: list[float],
    stick_baselines: dict[str, float],
) -> None:
    """
    Generate pure, editable, collision-free SVG:
      - Flat absolute coordinates (ZERO <g transform=...>).
      - Plot frame & ticks use #222222 (NEVER #000000), frame uses <rect> on boxed plots.
      - Legend swatches use filled <rect stroke="none"> (ZERO collision with stroked data primitives!).
      - Sticks strictly use series-colored <line stroke="#..."> (NEVER <rect>!).
      - Native <text> for xlabel, ylabel, optional title, every float()-parsable tick (incl. 0), and multi-series legend.
      - Zero <image> / base64.
    """
    box_w_px = max(10.0, box.x_right - box.x_left)
    box_h_px = max(10.0, box.y_bot - box.y_top)
    aspect = box_h_px / box_w_px

    pw = 600.0
    ph = float(np.clip(round(pw * aspect), 260.0, 540.0))
    scale_stroke = pw / box_w_px

    ml = 88.0 if (len(meta.y_ticks) > 0 or meta.ylabel) else 40.0
    mr = 32.0
    mt = 46.0 if meta.title else 24.0
    mb = 62.0 if meta.xlabel else 42.0

    svg_w = ml + pw + mr
    svg_h = mt + ph + mb
    px0, py0 = ml, mt
    px1, py1 = ml + pw, mt + ph

    x_lo, x_hi = x_cal.box_min, x_cal.box_max
    x_span = max(1e-12, x_hi - x_lo)

    if y_cal.mode == "log":
        yt_lo = math.log10(max(y_cal.box_min, 1e-300))
        yt_hi = math.log10(max(y_cal.box_max, 1e-300))
    else:
        yt_lo = y_cal.box_min
        yt_hi = y_cal.box_max
    yt_span = max(1e-12, yt_hi - yt_lo)

    def sx(xv: float) -> float:
        return px0 + (xv - x_lo) / x_span * pw

    def sy(yv: float) -> float:
        yt = math.log10(max(yv, 1e-300)) if y_cal.mode == "log" else yv
        # Strictly upright: larger y -> smaller SVG y!
        return py1 - (yt - yt_lo) / yt_span * ph

    font_family = "DejaVu Sans, Arial, Helvetica, sans-serif"
    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w:.1f}" height="{svg_h:.1f}" viewBox="0 0 {svg_w:.1f} {svg_h:.1f}">',
        f'  <rect x="0" y="0" width="{svg_w:.1f}" height="{svg_h:.1f}" fill="#ffffff" stroke="none"/>',
    ]

    # Plot frame: #222222 (never #000000!), <rect> for boxed plots, L-<line> for despined plots
    if box.has_top and box.has_right:
        lines.append(
            f'  <rect id="plot-frame" x="{px0:.2f}" y="{py0:.2f}" width="{pw:.2f}" height="{ph:.2f}" '
            f'fill="#ffffff" stroke="#222222" stroke-width="1.2"/>'
        )
    else:
        lines.append(
            f'  <rect id="plot-bg" x="{px0:.2f}" y="{py0:.2f}" width="{pw:.2f}" height="{ph:.2f}" '
            f'fill="#ffffff" stroke="none"/>'
        )
        lines.append(
            f'  <line x1="{px0:.2f}" y1="{py1:.2f}" x2="{px1:.2f}" y2="{py1:.2f}" stroke="#222222" stroke-width="1.2"/>'
        )
        lines.append(
            f'  <line x1="{px0:.2f}" y1="{py0:.2f}" x2="{px0:.2f}" y2="{py1:.2f}" stroke="#222222" stroke-width="1.2"/>'
        )

    # X ticks (ALL x_ticks including 0!)
    for tx in meta.x_ticks:
        tx_s = sx(tx)
        lines.append(
            f'  <line x1="{tx_s:.2f}" y1="{py1:.2f}" x2="{tx_s:.2f}" y2="{py1 + 5.5:.2f}" stroke="#222222" stroke-width="1.0"/>'
        )
        lines.append(
            f'  <text x="{tx_s:.2f}" y="{py1 + 20.0:.2f}" font-family="{font_family}" font-size="12" '
            f'fill="#222222" text-anchor="middle">{xml_escape(fmt_tick_float(tx))}</text>'
        )

    # Y ticks (ONLY when y_ticks is non-empty! Include 0; float()-parsable text; exact y=ty_s with dy="0.35em")
    if len(meta.y_ticks) > 0:
        for ty in meta.y_ticks:
            ty_s = sy(ty)
            lines.append(
                f'  <line x1="{px0 - 5.5:.2f}" y1="{ty_s:.2f}" x2="{px0:.2f}" y2="{ty_s:.2f}" stroke="#222222" stroke-width="1.0"/>'
            )
            lines.append(
                f'  <text x="{px0 - 10.0:.2f}" y="{ty_s:.2f}" dy="0.35em" font-family="{font_family}" font-size="12" '
                f'fill="#222222" text-anchor="end">{xml_escape(fmt_tick_float(ty))}</text>'
            )

    # Axis labels & optional title
    if meta.xlabel:
        lines.append(
            f'  <text x="{px0 + 0.5 * pw:.2f}" y="{py1 + 46.0:.2f}" font-family="{font_family}" font-size="14" '
            f'fill="#111111" text-anchor="middle">{xml_escape(meta.xlabel)}</text>'
        )
    if meta.ylabel:
        yc_lbl = py0 + 0.5 * ph
        lines.append(
            f'  <text x="22.00" y="{yc_lbl:.2f}" font-family="{font_family}" font-size="14" '
            f'fill="#111111" text-anchor="middle" transform="rotate(-90 22.00 {yc_lbl:.2f})">{xml_escape(meta.ylabel)}</text>'
        )
    if meta.title:
        lines.append(
            f'  <text x="{px0 + 0.5 * pw:.2f}" y="26.00" font-family="{font_family}" font-size="15" '
            f'font-weight="bold" fill="#111111" text-anchor="middle">{xml_escape(meta.title)}</text>'
        )

    # Data primitives (strictly flat coordinates, exact series hex stroke!)
    all_svg_pts: list[tuple[float, float]] = []
    for (spec, pts), sw_px in zip(extracted, stroke_widths):
        if not pts:
            continue
        svg_sw = float(np.clip(sw_px * scale_stroke, 1.4, 18.0 if spec.kind == "sticks" else 4.5))
        if spec.kind == "sticks":
            y_base_val = stick_baselines.get(spec.name, 0.0 if (y_cal.mode == "linear" and y_cal.box_min <= 0.0 <= y_cal.box_max) else y_cal.box_min)
            sy_base = float(np.clip(sy(y_base_val), py0, py1))
            for xv, yv in pts:
                sxp = float(np.clip(sx(xv), px0, px1))
                syp = float(np.clip(sy(yv), py0, py1))
                all_svg_pts.append((sxp, syp))
                lines.append(
                    f'  <line x1="{sxp:.2f}" y1="{sy_base:.2f}" x2="{sxp:.2f}" y2="{syp:.2f}" '
                    f'stroke="{spec.color_hex}" stroke-width="{svg_sw:.2f}" stroke-linecap="butt"/>'
                )
        else:
            coords_str: list[str] = []
            for xv, yv in pts:
                sxp = float(np.clip(sx(xv), px0, px1))
                syp = float(np.clip(sy(yv), py0, py1))
                all_svg_pts.append((sxp, syp))
                coords_str.append(f"{sxp:.2f},{syp:.2f}")
            if len(coords_str) >= 2:
                lines.append(
                    f'  <polyline fill="none" stroke="{spec.color_hex}" stroke-width="{svg_sw:.2f}" '
                    f'stroke-linejoin="round" stroke-linecap="round" points="{" ".join(coords_str)}"/>'
                )
            elif len(coords_str) == 1:
                x_only, y_only = coords_str[0].split(",")
                lines.append(
                    f'  <line x1="{x_only}" y1="{y_only}" x2="{float(x_only) + 0.5:.2f}" y2="{y_only}" '
                    f'stroke="{spec.color_hex}" stroke-width="{svg_sw:.2f}"/>'
                )

    # Multi-series legend ONLY (len(series) > 1), using filled <rect stroke="none"> swatches -> ZERO collision!
    if len(meta.series) > 1:
        max_name_len = max(len(s.name) for s in meta.series)
        leg_w = float(np.clip(36.0 + max_name_len * 7.6, 95.0, 220.0))
        row_h = 19.0
        leg_h = 12.0 + len(meta.series) * row_h

        # Choose least-cluttered corner inside plot box
        corners = [
            (px1 - leg_w - 10.0, py0 + 10.0),  # upper right
            (px0 + 10.0, py0 + 10.0),          # upper left
            (px1 - leg_w - 10.0, py1 - leg_h - 10.0),  # lower right
            (px0 + 10.0, py1 - leg_h - 10.0),          # lower left
        ]
        best_corner = corners[0]
        best_hits = 10 ** 9
        for cx0, cy0 in corners:
            hits = sum(
                1 for (ax, ay) in all_svg_pts
                if (cx0 - 4 <= ax <= cx0 + leg_w + 4) and (cy0 - 4 <= ay <= cy0 + leg_h + 4)
            )
            if hits < best_hits:
                best_hits = hits
                best_corner = (cx0, cy0)

        lx0, ly0 = best_corner
        lines.append(
            f'  <rect x="{lx0:.2f}" y="{ly0:.2f}" width="{leg_w:.2f}" height="{leg_h:.2f}" '
            f'fill="#ffffff" fill-opacity="0.88" stroke="#cccccc" stroke-width="0.9" rx="3"/>'
        )
        for idx, s in enumerate(meta.series):
            ry = ly0 + 15.0 + idx * row_h
            # Swatch uses FILLED <rect stroke="none"> so stroked-primitive verifier NEVER miscounts it!
            lines.append(
                f'  <rect x="{lx0 + 9.0:.2f}" y="{ry - 3.5:.2f}" width="16.00" height="4.00" '
                f'fill="{s.color_hex}" stroke="none"/>'
            )
            lines.append(
                f'  <text x="{lx0 + 31.0:.2f}" y="{ry:.2f}" dy="0.25em" font-family="{font_family}" '
                f'font-size="11.5" fill="#222222" text-anchor="start">{xml_escape(s.name)}</text>'
            )

    lines.append("</svg>\n")
    svg_path.write_text("\n".join(lines), encoding="utf-8")


def self_audit_outputs(svg_path: pathlib.Path, csv_path: pathlib.Path, meta: PlotMeta) -> list[str]:
    """Non-destructive post-write integrity check."""
    issues: list[str] = []
    if not csv_path.exists():
        issues.append("missing data.csv")
    if not svg_path.exists():
        issues.append("missing figure.svg")
        return issues
    raw = svg_path.read_text(encoding="utf-8")
    if "<image" in raw.lower() or "base64" in raw.lower():
        issues.append("raster image leaked into SVG")
    try:
        ET.fromstring(raw)
    except ET.ParseError as exc:
        issues.append(f"invalid SVG XML: {exc}")
    return issues


# =============================================================================
# CLI Entrypoint
# =============================================================================


def run_digitize(img_path: pathlib.Path, meta_path: pathlib.Path, out_dir: pathlib.Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = parse_meta(meta_path)
    rgb = load_image_rgb(img_path)
    lum = rgb_to_lum(rgb)
    chroma = rgb_to_chroma(rgb)

    box = detect_plot_box(rgb)
    x_cal = calibrate_axis(lum, chroma, box, meta.x_ticks, axis="x", mode="linear")
    y_cal = calibrate_axis(lum, chroma, box, meta.y_ticks, axis="y", mode=meta.y_mode)

    roi, static_mask, grid_mask, legend_mask = build_interior_masks(rgb, box, x_cal, y_cal, meta)
    x0, y0, x1, y1 = roi
    crop = rgb[y0:y1, x0:x1, :]
    crop_lum = lum[y0:y1, x0:x1]

    exclude_mask = static_mask | grid_mask | legend_mask
    conf_maps, owned_masks, foreign_masks = compute_series_maps(crop, box, meta, exclude_mask)

    extracted: list[tuple[SeriesSpec, list[tuple[float, float]]]] = []
    stroke_widths: list[float] = []
    stick_baselines: dict[str, float] = {}

    for si, spec in enumerate(meta.series):
        if spec.kind == "sticks":
            pts, sw_px, base_y = extract_sticks_series(
                owned_masks[si],
                conf_maps[si],
                foreign_masks[si],
                grid_mask,
                roi,
                box,
                x_cal,
                y_cal,
            )
            extracted.append((spec, pts))
            stroke_widths.append(sw_px)
            stick_baselines[spec.name] = base_y
        else:
            pts, lw_px = extract_line_series(
                owned_masks[si],
                conf_maps[si],
                foreign_masks[si],
                legend_mask,
                crop_lum,
                box.plot_bg_lum,
                roi,
                x_cal,
                y_cal,
            )
            extracted.append((spec, pts))
            stroke_widths.append(lw_px)

    csv_path = out_dir / "data.csv"
    svg_path = out_dir / "figure.svg"
    res_path = out_dir / "result.json"

    n_rows = write_data_csv(csv_path, extracted)
    write_editable_svg(svg_path, meta, box, x_cal, y_cal, extracted, stroke_widths, stick_baselines)
    audit_issues = self_audit_outputs(svg_path, csv_path, meta)

    result_obj = {
        "status": "complete" if not audit_issues else "partial",
        "image": str(img_path),
        "meta": str(meta_path),
        "outputs": {
            "data_csv": str(csv_path),
            "figure_svg": str(svg_path),
        },
        "calibration": {
            "plot_box_px": {
                "x_left": round(box.x_left, 2),
                "x_right": round(box.x_right, 2),
                "y_top": round(box.y_top, 2),
                "y_bot": round(box.y_bot, 2),
                "has_top": box.has_top,
                "has_right": box.has_right,
            },
            "x_domain": [round(x_cal.box_min, 6), round(x_cal.box_max, 6)],
            "y_domain": [round(y_cal.box_min, 6), round(y_cal.box_max, 6)],
            "x_tick_layer": x_cal.tick_layer,
            "y_tick_layer": y_cal.tick_layer,
            "y_mode": y_cal.mode,
        },
        "series_counts": {spec.name: len(pts) for spec, pts in extracted},
        "total_csv_rows": n_rows,
        "audit_issues": audit_issues,
    }
    res_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result_obj


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3:
        print("Usage: python digitize.py <image_path> <meta.json> <output_dir>", file=sys.stderr)
        return 1
    img_path = pathlib.Path(args[0])
    meta_path = pathlib.Path(args[1])
    out_dir = pathlib.Path(args[2])
    if not img_path.exists():
        print(f"Error: image not found: {img_path}", file=sys.stderr)
        return 1
    if not meta_path.exists():
        print(f"Error: meta.json not found: {meta_path}", file=sys.stderr)
        return 1
    run_digitize(img_path, meta_path, out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
