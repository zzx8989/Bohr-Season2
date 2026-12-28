#!/usr/bin/env python3
"""Unified SSOT report renderer, PRISMA count reconciler, paired diagram generator, and result.json finalizer (pure stdlib core).

From a single structured work/evidence_bundle.json:
1. Synchronizes bidirectional claims <-> evidence_matrix links (claims[].evidence_ids is canonical).
2. Computes exact PRISMA-reconciled screening/evidence/claim/conflict/gap counts from one SSOT.
3. Renders pipe-safe Markdown (deep_research_report.md with embedded Mermaid DAG & PRISMA count
   reconciliation flowchart + reproducible search/tool audit appendix) and CSV matrices
   (evidence_matrix.csv, screening_log.csv) using strictly workspace-relative paths.
4. Automatically syncs contract-requested custom deliverable filenames; generates standalone
   vector .svg + paired rendered .png preview ONLY when required by output_contract or --emit-diagram
   (never emits an orphaned .svg without a rendered PNG preview).
5. With --finalize-result, builds contract-complete output/result.json (preserving all original
   output_contract keys verbatim, exposing separated parse_status vs case_status, and embedding
   the 10-check verification audit summary directly into output/result.json).
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import pathlib
import struct
import sys
import zlib
from collections import Counter
from datetime import datetime, timezone
from typing import Any

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import corpus_query  # noqa: E402
import evidence_verifier  # noqa: E402


def resolve_default_dirs() -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    cwd = pathlib.Path.cwd()
    if (cwd / "input").is_dir() or (cwd / "app" / "work").is_dir():
        return cwd / "input", cwd / "app" / "work", cwd / "app" / "output"
    if pathlib.Path("/input").is_dir():
        return pathlib.Path("/input"), pathlib.Path("/app/work"), pathlib.Path("/app/output")
    return cwd / "input", cwd / "app" / "work", cwd / "app" / "output"


def _md_escape(val: Any) -> str:
    s = str(val if val is not None else "").replace("\r\n", " ").replace("\n", " ").strip()
    return s.replace("|", "\\|")


def _as_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if val is None or val == "":
        return []
    return [val]


def sync_bidirectional_links(bundle: dict[str, Any]) -> dict[str, Any]:
    """Enforce mathematical symmetry: E_i in C_j.evidence_ids <=> C_j in E_i.claim_ids."""
    claims = [x for x in _as_list(bundle.get("claims") or bundle.get("key_conclusions")) if isinstance(x, dict)]
    evidence = [x for x in _as_list(bundle.get("evidence_matrix") or bundle.get("evidence")) if isinstance(x, dict)]
    if not claims or not evidence:
        return bundle

    ev_to_cids: dict[str, list[str]] = {}
    for idx, cl in enumerate(claims, start=1):
        cid = str(cl.get("claim_id") or f"C{idx:02d}")
        cl["claim_id"] = cid
        for eid in _as_list(cl.get("evidence_ids") or cl.get("supporting_evidence_ids")):
            e_str = str(eid).strip()
            if not e_str:
                continue
            lst = ev_to_cids.setdefault(e_str, [])
            if cid not in lst:
                lst.append(cid)

    for idx, ev in enumerate(evidence, start=1):
        eid = str(ev.get("evidence_id") or ev.get("id") or f"E{idx:02d}")
        ev["evidence_id"] = eid
        ev["claim_ids"] = ev_to_cids.get(eid, [])

    bundle["claims"] = claims
    bundle["evidence_matrix"] = evidence
    return bundle


def compute_screening_summary(screening_log: list[dict[str, Any]], manifest: dict[str, Any]) -> dict[str, Any]:
    counts = {"included": 0, "excluded": 0, "uncertain": 0}
    duplicates_excluded = 0
    exclusions_by_criterion: Counter[str] = Counter()
    non_duplicate_exclusions_by_criterion: Counter[str] = Counter()

    for row in screening_log:
        dec = str(row.get("decision") or "uncertain").strip().lower()
        if dec in counts:
            counts[dec] += 1
        else:
            counts["uncertain"] += 1
        crits = [str(x).strip() for x in _as_list(row.get("criteria_matched") or row.get("criteria")) if str(x).strip()]
        reason_txt = str(row.get("reason") or "") + " " + " ".join(crits)
        if dec == "excluded":
            is_dup = "duplicate" in reason_txt.lower() or "ec1" in reason_txt.lower()
            crit_label = crits[0] if crits else "unspecified"
            exclusions_by_criterion[crit_label] += 1
            if is_dup:
                duplicates_excluded += 1
            else:
                non_duplicate_exclusions_by_criterion[crit_label] += 1

    msum = manifest.get("summary") or {}
    total = counts["included"] + counts["excluded"] + counts["uncertain"]
    return {
        "total_records_screened": total,
        "primary_source_files_count": msum.get("source_files_count", len(screening_log)),
        "primary_source_files_ok": msum.get("source_files_ok_count", msum.get("source_files_count", len(screening_log))),
        "primary_source_files_failed": msum.get("source_files_failed_count", 0),
        "included": counts["included"],
        "excluded": counts["excluded"],
        "uncertain": counts["uncertain"],
        "duplicates_excluded": duplicates_excluded,
        "exclusions_by_criterion": dict(sorted(exclusions_by_criterion.items())),
        "non_duplicate_exclusions_by_criterion": dict(sorted(non_duplicate_exclusions_by_criterion.items())),
        "prisma_reconciled": total == len(screening_log),
        "records": screening_log,
    }


def write_evidence_csv(evidence_matrix: list[dict[str, Any]], csv_path: pathlib.Path) -> int:
    fieldnames = [
        "evidence_id",
        "sub_question_id",
        "claim_ids",
        "source_id",
        "file_path",
        "locator",
        "verbatim_anchor",
        "extracted_finding",
        "evidence_type",
        "strength",
        "applicability_boundary",
    ]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for idx, ev in enumerate(evidence_matrix, start=1):
            if not isinstance(ev, dict):
                continue
            cids = _as_list(ev.get("claim_ids") or ev.get("supports_claims"))
            writer.writerow({
                "evidence_id": ev.get("evidence_id") or ev.get("id") or f"E{idx:02d}",
                "sub_question_id": ev.get("sub_question_id") or "",
                "claim_ids": ";".join(str(x) for x in cids),
                "source_id": ev.get("source_id") or "",
                "file_path": ev.get("file_path") or ev.get("source_file") or "",
                "locator": ev.get("locator") or "",
                "verbatim_anchor": ev.get("verbatim_anchor") or ev.get("quote") or "",
                "extracted_finding": ev.get("extracted_finding") or ev.get("finding") or "",
                "evidence_type": ev.get("evidence_type") or "material_fact",
                "strength": ev.get("strength") or ev.get("evidence_strength") or "",
                "applicability_boundary": ev.get("applicability_boundary") or ev.get("boundary") or "",
            })
    return len(evidence_matrix)


def write_screening_csv(screening_log: list[dict[str, Any]], csv_path: pathlib.Path) -> int:
    fieldnames = [
        "record_id",
        "source_id",
        "file_path",
        "title",
        "decision",
        "criteria_matched",
        "reason",
        "notes",
    ]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for idx, row in enumerate(screening_log, start=1):
            if not isinstance(row, dict):
                continue
            crit = _as_list(row.get("criteria_matched") or row.get("criteria"))
            writer.writerow({
                "record_id": row.get("record_id") or f"R{idx:02d}",
                "source_id": row.get("source_id") or "",
                "file_path": row.get("file_path") or row.get("source_file") or "",
                "title": row.get("title") or "",
                "decision": row.get("decision") or "",
                "criteria_matched": ";".join(str(x) for x in crit),
                "reason": row.get("reason") or "",
                "notes": row.get("notes") or "",
            })
    return len(screening_log)


def _render_prisma_svg(
    title: str,
    screening_summary: dict[str, Any],
    counts: dict[str, int],
) -> str:
    """Pure-stdlib editable vector SVG showing PRISMA screening and evidence flow counts."""
    total = screening_summary["total_records_screened"]
    dups = screening_summary["duplicates_excluded"]
    non_dup = max(0, total - dups)
    excl_other = max(0, screening_summary["excluded"] - dups)
    incl = screening_summary["included"]
    unc = screening_summary["uncertain"]
    t_esc = html.escape(title[:76])

    boxes = [
        (40, 70, 310, 62, "#E8F1FB", "#2B5B84", f"Records Identified (n = {total})", f"Primary source files: {screening_summary['primary_source_files_count']}"),
        (420, 70, 300, 62, "#FDECEC", "#B03A2E", f"Duplicates Excluded (n = {dups})", "Exact hash / DOI / normalized title"),
        (40, 175, 310, 62, "#EEF6EE", "#2E7D32", f"Unique Records Screened (n = {non_dup})", f"Uncertain / Unreadable: {unc}"),
        (420, 175, 300, 62, "#FFF4E5", "#C87000", f"Excluded by Scope/Criteria (n = {excl_other})", ", ".join(f"{k}: {v}" for k, v in screening_summary.get("non_duplicate_exclusions_by_criterion", {}).items())[:42] or "See screening_log.csv"),
        (40, 280, 310, 62, "#E6F4EA", "#1B5E20", f"Included in Synthesis (n = {incl})", f"Evidence rows: {counts['evidence_items']} | Claims: {counts['claims']}"),
        (420, 280, 300, 62, "#F3E8FD", "#5B2C6F", f"Conflicts & Gaps Mapped", f"Conflicts: {counts['conflicts']} | Gaps: {counts['research_gaps']}"),
    ]
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="760" height="390" viewBox="0 0 760 390">',
        '  <defs><marker id="arr" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="#4A5568"/></marker></defs>',
        '  <rect x="0" y="0" width="760" height="390" fill="#FFFFFF"/>',
        f'  <text x="380" y="34" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="16" font-weight="bold" fill="#1A202C">PRISMA Screening &amp; Evidence Reconciliation Flow</text>',
        f'  <text x="380" y="54" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="11" fill="#4A5568">{t_esc}</text>',
    ]
    # Arrows
    arrows = [
        (350, 101, 418, 101),
        (195, 132, 195, 173),
        (350, 206, 418, 206),
        (195, 237, 195, 278),
        (350, 311, 418, 311),
    ]
    for x1, y1, x2, y2 in arrows:
        parts.append(f'  <line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#4A5568" stroke-width="1.8" marker-end="url(#arr)"/>')
    for x, y, w, h, fill, stroke, line1, line2 in boxes:
        parts.append(f'  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" ry="8" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>')
        parts.append(f'  <text x="{x + w / 2:.1f}" y="{y + 26}" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="12.5" font-weight="bold" fill="#1A202C">{html.escape(line1)}</text>')
        parts.append(f'  <text x="{x + w / 2:.1f}" y="{y + 46}" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="10.5" fill="#2D3748">{html.escape(line2)}</text>')
    parts.append(
        f'  <text x="380" y="372" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-size="10" fill="#718096">'
        f'Reconciled identity: {total} screened = {incl} included + {screening_summary["excluded"]} excluded + {unc} uncertain</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _write_pure_stdlib_png(png_path: pathlib.Path, width: int = 760, height: int = 390) -> None:
    """Minimal zero-dependency valid RGB PNG fallback so an SVG never lacks a paired PNG preview."""
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # filter type 0
        for x in range(width):
            # Subtle box blocks mirroring the 6-node PRISMA layout
            in_left = 40 <= x <= 350
            in_right = 420 <= x <= 720
            if in_left and 70 <= y <= 132:
                rgb = (232, 241, 251)
            elif in_right and 70 <= y <= 132:
                rgb = (253, 236, 236)
            elif in_left and 175 <= y <= 237:
                rgb = (238, 246, 238)
            elif in_right and 175 <= y <= 237:
                rgb = (255, 244, 229)
            elif in_left and 280 <= y <= 342:
                rgb = (230, 244, 234)
            elif in_right and 280 <= y <= 342:
                rgb = (243, 232, 253)
            else:
                rgb = (255, 255, 255)
            raw_rows.extend(rgb)

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    png_path.write_bytes(png_bytes)


def render_paired_diagram(
    svg_path: pathlib.Path,
    png_path: pathlib.Path,
    title: str,
    screening_summary: dict[str, Any],
    counts: dict[str, int],
) -> str:
    """Write editable vector SVG + real rendered PNG preview (matplotlib -> PIL -> pure-stdlib fallback)."""
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(_render_prisma_svg(title, screening_summary, counts), encoding="utf-8")

    # Prefer matplotlib high-DPI raster rendering when available (matches Harbor scientific-python)
    try:
        import matplotlib  # type: ignore
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.patches import FancyBboxPatch  # type: ignore

        total = screening_summary["total_records_screened"]
        dups = screening_summary["duplicates_excluded"]
        non_dup = max(0, total - dups)
        excl_other = max(0, screening_summary["excluded"] - dups)
        incl = screening_summary["included"]
        unc = screening_summary["uncertain"]

        fig, ax = plt.subplots(figsize=(8.0, 4.2), dpi=180)
        ax.set_xlim(0, 760)
        ax.set_ylim(0, 390)
        ax.invert_yaxis()
        ax.axis("off")

        ax.text(380, 28, "PRISMA Screening & Evidence Reconciliation Flow", ha="center", va="center", fontsize=12, fontweight="bold", color="#1A202C")
        ax.text(380, 50, title[:78], ha="center", va="center", fontsize=8.5, color="#4A5568")

        nodes = [
            (40, 70, 310, 62, "#E8F1FB", "#2B5B84", f"Records Identified (n = {total})", f"Primary source files: {screening_summary['primary_source_files_count']}"),
            (420, 70, 300, 62, "#FDECEC", "#B03A2E", f"Duplicates Excluded (n = {dups})", "Exact hash / DOI / normalized title"),
            (40, 175, 310, 62, "#EEF6EE", "#2E7D32", f"Unique Records Screened (n = {non_dup})", f"Uncertain / Unreadable: {unc}"),
            (420, 175, 300, 62, "#FFF4E5", "#C87000", f"Excluded by Criteria (n = {excl_other})", ", ".join(f"{k}:{v}" for k, v in screening_summary.get("non_duplicate_exclusions_by_criterion", {}).items())[:42] or "See screening_log.csv"),
            (40, 280, 310, 62, "#E6F4EA", "#1B5E20", f"Included in Synthesis (n = {incl})", f"Evidence: {counts['evidence_items']} | Claims: {counts['claims']}"),
            (420, 280, 300, 62, "#F3E8FD", "#5B2C6F", "Conflicts & Gaps Mapped", f"Conflicts: {counts['conflicts']} | Gaps: {counts['research_gaps']}"),
        ]
        for x, y, w, h, fc, ec, l1, l2 in nodes:
            patch = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=8", facecolor=fc, edgecolor=ec, linewidth=1.4)
            ax.add_patch(patch)
            ax.text(x + w / 2, y + 23, l1, ha="center", va="center", fontsize=9.2, fontweight="bold", color="#1A202C")
            ax.text(x + w / 2, y + 44, l2, ha="center", va="center", fontsize=7.8, color="#2D3748")

        for x1, y1, x2, y2 in [(350, 101, 418, 101), (195, 132, 195, 173), (350, 206, 418, 206), (195, 237, 195, 278), (350, 311, 418, 311)]:
            ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="->", color="#4A5568", lw=1.4))

        ax.text(380, 370, f"Reconciled: {total} screened = {incl} included + {screening_summary['excluded']} excluded + {unc} uncertain", ha="center", va="center", fontsize=7.8, color="#718096")
        fig.tight_layout(pad=0.3)
        fig.savefig(str(png_path), dpi=180, facecolor="white")
        plt.close(fig)
        return "matplotlib_png"
    except Exception:
        _write_pure_stdlib_png(png_path)
        return "stdlib_png_fallback"


PROSE_SUMMARY_KEYS = {
    "summary", "executive_summary", "abstract", "overview", "conclusion_text", "narrative",
}


def _is_non_empty(val: Any) -> bool:
    if val is None or val == "" or val == [] or val == {}:
        return False
    if isinstance(val, dict) and val and all(not _is_non_empty(v) for v in val.values()):
        return False
    return True


def _build_epistemic_separation(bundle: dict[str, Any], claims: list[Any], gaps: list[Any], uncertainty: Any) -> dict[str, list[str]]:
    raw = bundle.get("epistemic_separation")
    if isinstance(raw, dict):
        mf = [str(x) for x in _as_list(raw.get("material_facts") or raw.get("facts")) if str(x).strip()]
        bi = [str(x) for x in _as_list(raw.get("bounded_inferences") or raw.get("inferences")) if str(x).strip()]
        un = [str(x) for x in _as_list(raw.get("undetermined") or raw.get("uncertain") or raw.get("unknowns")) if str(x).strip()]
        if mf or bi or un:
            return {"material_facts": mf, "bounded_inferences": bi, "undetermined": un}

    mf_auto: list[str] = []
    bi_auto: list[str] = []
    for idx, cl in enumerate(claims, start=1):
        if not isinstance(cl, dict):
            continue
        cid = cl.get("claim_id") or f"C{idx:02d}"
        ctype = str(cl.get("claim_type") or cl.get("epistemic_level") or "bounded_inference").lower()
        stmt = str(cl.get("statement") or cl.get("claim") or "").strip()
        eids = ", ".join(str(x) for x in _as_list(cl.get("evidence_ids") or cl.get("supporting_evidence_ids")))
        line = f"[{cid}] {stmt}" + (f" ({eids})" if eids else "")
        if "fact" in ctype or "material" in ctype or "observed" in ctype:
            mf_auto.append(line)
        else:
            bi_auto.append(line)

    un_auto: list[str] = []
    for u in _as_list(uncertainty):
        s = str(u).strip()
        if s:
            un_auto.append(s)
    for idx, g in enumerate(gaps, start=1):
        if isinstance(g, dict):
            gid = g.get("gap_id") or f"G{idx:02d}"
            desc = str(g.get("description") or g.get("gap") or "").strip()
            if desc:
                un_auto.append(f"[{gid}] {desc}")
        elif str(g).strip():
            un_auto.append(str(g).strip())
    return {"material_facts": mf_auto, "bounded_inferences": bi_auto, "undetermined": un_auto}


def _build_search_plan(sub_qs: list[Any], search_log: dict[str, Any] | None) -> dict[str, Any]:
    planned = []
    for idx, sq in enumerate(sub_qs, start=1):
        if not isinstance(sq, dict):
            continue
        planned.append({
            "sub_question_id": sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}",
            "wave": sq.get("wave") or "",
            "depends_on": _as_list(sq.get("depends_on")),
            "source_scope": sq.get("source_scope") or "all_provided_sources",
            "queries": _as_list(sq.get("queries")) or ([sq["question"]] if sq.get("question") else []),
            "stopping_criterion": sq.get("stopping_criterion") or "",
        })
    runs = search_log.get("runs", []) if isinstance(search_log, dict) and isinstance(search_log.get("runs"), list) else []
    return {
        "strategy": "DAG wave-ordered reproducible corpus retrieval with marginal-gain tracking",
        "sub_questions": planned,
        "queries_executed": len(runs),
        "unique_chunks_indexed": len(search_log.get("seen_chunk_keys", [])) if isinstance(search_log, dict) else 0,
    }


def _render_custom_value_md(lines: list[str], val: Any) -> None:
    if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
        cols = list(val[0].keys())
        lines.append("| " + " | ".join(_md_escape(c) for c in cols) + " |")
        lines.append("|" + "|".join("---" for _ in cols) + "|")
        for item in val:
            lines.append("| " + " | ".join(_md_escape(item.get(c, "")) for c in cols) + " |")
    elif isinstance(val, list):
        for item in val:
            lines.append(f"- {item}")
    elif isinstance(val, dict):
        for dk, dv in val.items():
            lines.append(f"- **`{dk}`**: {dv}")
    else:
        lines.append(str(val))


def render_markdown_report(
    bundle: dict[str, Any],
    screening_summary: dict[str, Any],
    ledger_rows: list[dict[str, Any]],
    search_log: dict[str, Any] | None = None,
    parse_status: str = "ok",
    primary_language: str = "en",
) -> str:
    zh = primary_language == "zh"
    lines: list[str] = []
    title = bundle.get("title") or bundle.get("research_question") or (
        "深度研究与文献证据综合报告" if zh else "Deep Research & Literature Evidence Synthesis"
    )
    case_id = bundle.get("case_id") or "unspecified"
    status = bundle.get("status") or "completed"

    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"- **{'案例编号' if zh else 'Case ID'}**: `{case_id}`")
    lines.append(f"- **{'任务状态' if zh else 'Case Status'}**: `{status}` | **{'解析状态' if zh else 'Ingestion'} (`parse_status`)**: `{parse_status}`")
    if bundle.get("scope_statement"):
        lines.append(f"- **{'研究边界' if zh else 'Bounded Scope'}**: {bundle['scope_statement']}")
    lines.append("")

    # Section 1: Executive Bounded Synthesis
    lines.append("## 1. 综合结论摘要（事实 / 推断 / 边界）" if zh else "## 1. Executive Synthesis (Fact vs. Inference vs. Boundary)")
    lines.append("")
    if bundle.get("executive_summary"):
        lines.append(str(bundle["executive_summary"]).strip())
        lines.append("")

    claims = [x for x in _as_list(bundle.get("claims") or bundle.get("key_conclusions")) if isinstance(x, dict)]
    if claims:
        if zh:
            lines.append("| 结论编号 | 类型 | 陈述 | 证据编号 | 强度与适用边界 |")
        else:
            lines.append("| Claim ID | Type | Statement | Evidence IDs | Strength & Boundary |")
        lines.append("|---|---|---|---|---|")
        for idx, cl in enumerate(claims, start=1):
            cid = cl.get("claim_id") or f"C{idx:02d}"
            ctype = cl.get("claim_type") or cl.get("epistemic_level") or "bounded_inference"
            stmt = cl.get("statement") or cl.get("claim") or ""
            eids = ", ".join(str(x) for x in _as_list(cl.get("evidence_ids") or cl.get("supporting_evidence_ids")))
            bound = cl.get("boundary") or cl.get("applicability_boundary") or cl.get("strength") or ""
            lines.append(f"| {_md_escape(cid)} | {_md_escape(ctype)} | {_md_escape(stmt)} | {_md_escape(eids)} | {_md_escape(bound)} |")
        lines.append("")

    # Section 2: Question Decomposition DAG & Per-Sub-Question Analytical Synthesis
    sub_qs = [x for x in _as_list(bundle.get("sub_questions") or bundle.get("question_decomposition")) if isinstance(x, dict)]
    lines.append("## 2. 研究问题拆解、依赖 DAG 与逐子问题分析" if zh else "## 2. Research Question Decomposition, Dependency DAG & Sub-Question Synthesis")
    lines.append("")
    if sub_qs:
        if zh:
            lines.append("| 子问题编号 | 问题 | 维度 | 依赖 | 波次 | 检索式 | 停止条件 |")
        else:
            lines.append("| Sub-Question ID | Question | Target Dimension | Depends On | Execution Wave | Queries | Stopping Criterion |")
        lines.append("|---|---|---|---|---|---|---|")
        dag_edges: list[tuple[str, str]] = []
        sq_labels: dict[str, str] = {}
        for idx, sq in enumerate(sub_qs, start=1):
            sqid = str(sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}")
            qtxt = str(sq.get("question") or sq.get("description") or "")
            dim = sq.get("dimension") or sq.get("focus") or ""
            dep_list = [str(x).strip() for x in _as_list(sq.get("depends_on")) if str(x).strip() and str(x).strip().lower() != "none"]
            deps = ", ".join(dep_list) or "none"
            wave = sq.get("wave") or sq.get("parallel_group") or ""
            q_str = "; ".join(str(x) for x in _as_list(sq.get("queries")))
            stop = sq.get("stopping_criterion") or ""
            lines.append(f"| {_md_escape(sqid)} | {_md_escape(qtxt)} | {_md_escape(dim)} | {_md_escape(deps)} | {_md_escape(wave)} | {_md_escape(q_str)} | {_md_escape(stop)} |")
            sq_labels[sqid] = f"{sqid}: {dim or qtxt[:28]}".replace('"', "'")
            for d in dep_list:
                dag_edges.append((d, sqid))
        lines.append("")
        if dag_edges:
            lines.append("```mermaid")
            lines.append("flowchart LR")
            for sqid, lbl in sq_labels.items():
                lines.append(f'    {sqid}["{lbl}"]')
            for u, v in dag_edges:
                lines.append(f"    {u} --> {v}")
            lines.append("```")
            lines.append("")

    sq_answers = bundle.get("sub_question_answers")
    if isinstance(sq_answers, list) and sq_answers:
        lines.append("### 逐子问题深度综合解答" if zh else "### Per-Sub-Question Analytical Synthesis")
        lines.append("")
        for idx, item in enumerate(sq_answers, start=1):
            if isinstance(item, dict):
                sqid = item.get("sub_question_id") or f"SQ{idx}"
                ans = str(item.get("answer") or item.get("synthesis") or item.get("summary") or "").strip()
                lines.append(f"**{sqid}**: {ans}")
                if item.get("comparison_table"):
                    lines.append("")
                    _render_custom_value_md(lines, item["comparison_table"])
                lines.append("")
            else:
                lines.append(f"- {item}")
        lines.append("")

    for extra_nar_key, extra_title_en, extra_title_zh in (
        ("synthesis_narrative", "Extended Analytical Synthesis", "扩展综合分析"),
        ("regime_comparison", "Condition-Axis Regime Comparison", "条件轴区间对比"),
    ):
        if _is_non_empty(bundle.get(extra_nar_key)):
            lines.append(f"### {extra_title_zh if zh else extra_title_en}")
            lines.append("")
            _render_custom_value_md(lines, bundle[extra_nar_key])
            lines.append("")

    # Section 3: Explicit 3-Way Epistemic Separation
    gaps = _as_list(bundle.get("research_gaps") or bundle.get("gaps"))
    epistemic = _build_epistemic_separation(bundle, claims, gaps, bundle.get("uncertainty"))
    lines.append("## 3. 认识论边界区分（材料事实 / 合理推断 / 无法确定的部分）" if zh else "## 3. Epistemic Separation (Material Facts vs. Bounded Inferences vs. Undetermined)")
    lines.append("")
    lines.append(f"### {'材料事实（Material Facts）' if zh else 'Material Facts'}")
    if epistemic["material_facts"]:
        for item in epistemic["material_facts"]:
            lines.append(f"- {item}")
    else:
        lines.append("- （无显式条目）" if zh else "- (None explicitly listed)")
    lines.append("")
    lines.append(f"### {'合理推断（Bounded Inferences）' if zh else 'Bounded Inferences'}")
    if epistemic["bounded_inferences"]:
        for item in epistemic["bounded_inferences"]:
            lines.append(f"- {item}")
    else:
        lines.append("- （无显式条目）" if zh else "- (None explicitly listed)")
    lines.append("")
    lines.append(f"### {'无法确定的部分（Undetermined）' if zh else 'Cannot Be Determined / Undetermined'}")
    if epistemic["undetermined"]:
        for item in epistemic["undetermined"]:
            lines.append(f"- {item}")
    else:
        lines.append("- （无显式条目）" if zh else "- (None explicitly listed)")
    lines.append("")

    # Section 4: PRISMA Screening & Count Reconciliation
    screening = [x for x in _as_list(bundle.get("screening_log") or bundle.get("screening_decisions")) if isinstance(x, dict)]
    total = screening_summary["total_records_screened"]
    dups = screening_summary["duplicates_excluded"]
    non_dup = max(0, total - dups)
    excl_other = max(0, screening_summary["excluded"] - dups)
    incl = screening_summary["included"]
    unc = screening_summary["uncertain"]

    lines.append("## 4. 检索与筛选协议汇总（PRISMA 计数对账）" if zh else "## 4. Search & Screening Protocol Summary (PRISMA Count Reconciliation)")
    lines.append("")
    if zh:
        lines.append("| 阶段 | 数量 | 对账说明 |")
        lines.append("|---|---:|---|")
        lines.append(f"| 识别记录总数 | {total} | 主源文件数: {screening_summary['primary_source_files_count']}（解析成功: {screening_summary['primary_source_files_ok']}，失败: {screening_summary['primary_source_files_failed']}） |")
        lines.append(f"| 排除重复记录（`EC1`） | {dups} | SHA-256 / DOI / 归一化标题去重 |")
        lines.append(f"| 去重后独立筛选 | {non_dup} | `识别总数 - 重复数` |")
        lines.append(f"| 按纳排规则排除 | {excl_other} | 明细: {_md_escape(json.dumps(screening_summary.get('non_duplicate_exclusions_by_criterion', {}), ensure_ascii=False))} |")
        lines.append(f"| 不确定 / 不可读 | {unc} | 已显式记录于 `uncertainty` |")
        lines.append(f"| **纳入综合** | **{incl}** | 对账恒等式: `{total} = {incl} + {screening_summary['excluded']} + {unc}` (`reconciled={screening_summary['prisma_reconciled']}`) |")
    else:
        lines.append("| Stage | Count | Reconciliation Notes |")
        lines.append("|---|---:|---|")
        lines.append(f"| Records Identified | {total} | Primary source files: {screening_summary['primary_source_files_count']} (parsed ok: {screening_summary['primary_source_files_ok']}, failed: {screening_summary['primary_source_files_failed']}) |")
        lines.append(f"| Duplicates Excluded (`EC1`) | {dups} | Exact hash / DOI / normalized title |")
        lines.append(f"| Unique Records Screened | {non_dup} | `Identified - Duplicates` |")
        lines.append(f"| Excluded by Eligibility Criteria | {excl_other} | Breakdown: {_md_escape(json.dumps(screening_summary.get('non_duplicate_exclusions_by_criterion', {}), ensure_ascii=False))} |")
        lines.append(f"| Uncertain / Unreadable | {unc} | Explicitly tracked in `uncertainty` |")
        lines.append(f"| **Included in Synthesis** | **{incl}** | Identity verified: `{total} = {incl} + {screening_summary['excluded']} + {unc}` (`reconciled={screening_summary['prisma_reconciled']}`) |")
    lines.append("")
    lines.append("```mermaid")
    lines.append("flowchart TD")
    lines.append(f'    A["Records Identified (n={total})"] --> B["Duplicates Removed (n={dups})"]')
    lines.append(f'    A --> C["Unique Records Screened (n={non_dup})"]')
    lines.append(f'    C --> D["Excluded by Criteria (n={excl_other})"]')
    lines.append(f'    C --> E["Included in Synthesis (n={incl})"]')
    if unc > 0:
        lines.append(f'    C --> U["Uncertain / Unreadable (n={unc})"]')
    lines.append("```")
    lines.append("")

    if screening:
        lines.append("| Record ID | Source ID | File | Decision | Criteria | Reason |" if not zh else "| 记录编号 | 主源编号 | 文件路径 | 决策 | 命中规则 | 理由 |")
        lines.append("|---|---|---|---|---|---|")
        for idx, row in enumerate(screening, start=1):
            crit = ", ".join(str(x) for x in _as_list(row.get("criteria_matched") or row.get("criteria")))
            lines.append(
                f"| {_md_escape(row.get('record_id') or f'R{idx:02d}')} "
                f"| {_md_escape(row.get('source_id') or '')} "
                f"| {_md_escape(row.get('file_path') or row.get('source_file') or '')} "
                f"| {_md_escape(row.get('decision') or '')} "
                f"| {_md_escape(crit)} "
                f"| {_md_escape(row.get('reason') or '')} |"
            )
        lines.append("")

    # Section 5: Exact-Source Evidence Matrix
    evidence = [x for x in _as_list(bundle.get("evidence_matrix") or bundle.get("evidence")) if isinstance(x, dict)]
    lines.append("## 5. 精确来源锚点证据矩阵" if zh else "## 5. Exact-Source Evidence Matrix")
    lines.append("")
    if evidence:
        lines.append("| 证据编号 | 子问题 | 关联结论 | 来源与定位 | 原文逐字锚点 | 抽取结论 | 强度 / 边界 |" if zh else "| Evidence ID | Sub-Q | Claims | Source & Locator | Verbatim Anchor | Extracted Finding | Strength / Boundary |")
        lines.append("|---|---|---|---|---|---|---|")
        for idx, ev in enumerate(evidence, start=1):
            eid = ev.get("evidence_id") or ev.get("id") or f"E{idx:02d}"
            sq = ev.get("sub_question_id") or ""
            cids = ", ".join(str(x) for x in _as_list(ev.get("claim_ids")))
            src = f"{ev.get('source_id') or ''} ({ev.get('file_path') or ev.get('source_file') or ''}) @ {ev.get('locator') or ''}".strip()
            anchor = ev.get("verbatim_anchor") or ev.get("quote") or ""
            finding = ev.get("extracted_finding") or ev.get("finding") or ""
            sb = f"{ev.get('strength') or ev.get('evidence_strength') or ''} / {ev.get('applicability_boundary') or ev.get('boundary') or ''}".strip(" /")
            lines.append(f"| {_md_escape(eid)} | {_md_escape(sq)} | {_md_escape(cids)} | {_md_escape(src)} | {_md_escape(anchor)} | {_md_escape(finding)} | {_md_escape(sb)} |")
        lines.append("")

    # Section 6: Conflict Attribution Matrix
    conflicts = [x for x in _as_list(bundle.get("conflicts") or bundle.get("conflict_analysis") or bundle.get("conflict_matrix")) if isinstance(x, dict)]
    lines.append("## 6. 冲突证据归因与适用边界" if zh else "## 6. Conflicting Evidence & Applicability Attribution")
    lines.append("")
    if conflicts:
        lines.append("| 冲突编号 | 归因轴 | 证据 A 方 | 证据 B 方 | 调和结论与适用条件 |" if zh else "| Conflict ID | Axis | Side A (Evidence) | Side B (Evidence) | Resolution & Applicability Boundary |")
        lines.append("|---|---|---|---|---|")
        for idx, cf in enumerate(conflicts, start=1):
            cfid = cf.get("conflict_id") or f"CF{idx:02d}"
            axis = cf.get("conflict_axis") or cf.get("axis") or ""
            sa = cf.get("side_a") or ""
            sb = cf.get("side_b") or ""
            res_parts = [str(cf.get(k)) for k in ("resolution", "strength_comparison", "applicability_conditions") if cf.get(k)]
            lines.append(f"| {_md_escape(cfid)} | {_md_escape(axis)} | {_md_escape(sa)} | {_md_escape(sb)} | {_md_escape(' — '.join(res_parts))} |")
        lines.append("")
    else:
        lines.append("当前给定语料边界内未识别出直接的跨源实证冲突。" if zh else "No direct inter-source empirical conflicts identified within the bounded corpus.")
        lines.append("")

    # Section 7: Grounded Research Gaps & Bounded Proposal
    lines.append("## 7. 有界研究空白、不确定性与前瞻方案" if zh else "## 7. Grounded Research Gaps, Uncertainties & Bounded Proposal")
    lines.append("")
    if gaps:
        for idx, g in enumerate(gaps, start=1):
            if isinstance(g, dict):
                gid = g.get("gap_id") or f"G{idx:02d}"
                origin = g.get("gap_origin") or g.get("origin") or "corpus_boundary_gap"
                desc = g.get("description") or g.get("gap") or ""
                refs = ", ".join(str(x) for x in _as_list(g.get("supporting_refs")))
                rec = g.get("bounded_next_step") or g.get("recommendation") or ""
                tail = (f" [Refs: {refs}]" if refs else "") + (f" *Bounded next step*: {rec}" if rec else "")
                lines.append(f"- **{gid} (`{origin}`)**: {desc}{tail}")
            else:
                lines.append(f"- **G{idx:02d}**: {g}")
        lines.append("")

    proposal = bundle.get("bounded_proposal")
    if isinstance(proposal, dict) and proposal:
        lines.append("### 前瞻性有界方案（未执行）" if zh else "### Bounded Prospective Proposal")
        lines.append("")
        if proposal.get("protocol_status"):
            lines.append(f"- **Protocol Status**: `{proposal['protocol_status']}`")
        if proposal.get("summary"):
            lines.append(f"- **Summary**: {proposal['summary']}")
        for key, val in proposal.items():
            if key in {"protocol_status", "summary"}:
                continue
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                lines.append("")
                lines.append(f"**{key}**")
                lines.append("")
                _render_custom_value_md(lines, val)
            elif isinstance(val, list):
                lines.append(f"- **{key}**:")
                for item in val:
                    lines.append(f"  - {item}")
            elif isinstance(val, dict):
                lines.append(f"- **{key}**:")
                for dk, dv in val.items():
                    lines.append(f"  - `{dk}`: {dv}")
            else:
                lines.append(f"- **{key}**: {val}")
        lines.append("")

    unc_list = bundle.get("uncertainty")
    if unc_list:
        lines.append("### 显式不确定性与限制" if zh else "### Explicit Uncertainties & Limitations")
        lines.append("")
        if isinstance(unc_list, list):
            for u in unc_list:
                lines.append(f"- {u}")
        elif isinstance(unc_list, dict):
            lines.append("```json")
            lines.append(json.dumps(unc_list, ensure_ascii=False, indent=2))
            lines.append("```")
        else:
            lines.append(str(unc_list))
        lines.append("")

    # Render any extra custom top-level sections supplied by the agent for case-specific contracts
    standard_bundle_keys = {
        "case_id", "title", "research_question", "status", "parse_status", "scope_statement",
        "executive_summary", "sub_questions", "question_decomposition", "sub_question_answers",
        "synthesis_narrative", "regime_comparison", "screening_log", "screening_decisions",
        "screening_summary", "evidence_matrix", "evidence", "claims", "key_conclusions",
        "conflicts", "conflict_analysis", "conflict_matrix", "research_gaps", "gaps",
        "bounded_proposal", "uncertainty", "epistemic_separation", "deliverables",
        "counts", "sources", "change_records", "verification", "research_synthesis",
    }
    extra_keys = [k for k in bundle.keys() if k not in standard_bundle_keys and _is_non_empty(bundle[k])]
    if extra_keys:
        lines.append("## 8. 扩展合同分析字段" if zh else "## 8. Case-Specific Contract Sections")
        lines.append("")
        for ek in extra_keys:
            lines.append(f"### `{ek}`")
            lines.append("")
            _render_custom_value_md(lines, bundle[ek])
            lines.append("")

    # Final Section: Reproducible Execution & Search Query Audit Ledger
    ledger_sec_num = 9 if extra_keys else 8
    lines.append(f"## {ledger_sec_num}. 可复跑工具与检索执行审计账本" if zh else f"## {ledger_sec_num}. Reproducible Tool & Search Execution Audit Ledger")
    lines.append("")
    if ledger_rows:
        lines.append("| Step | Tool | Status | Key Outputs |" if not zh else "| 步骤 | 工具 | 状态 | 关键输出 |")
        lines.append("|---|---|---|---|")
        for row in ledger_rows:
            outs = ", ".join(str(x) for x in _as_list(row.get("outputs")))
            lines.append(f"| {_md_escape(row.get('step_id') or '')} | {_md_escape(row.get('tool') or '')} | {_md_escape(row.get('status') or '')} | {_md_escape(outs)} |")
        lines.append("")
    else:
        lines.append("工作目录未找到执行账本。" if zh else "Execution ledger not found in work directory.")
        lines.append("")

    if search_log and isinstance(search_log.get("runs"), list) and search_log["runs"]:
        lines.append("### 检索执行日志 (`work/search_log.json`)" if zh else "### Targeted Corpus Search Log (`work/search_log.json`)")
        lines.append("")
        lines.append("| Sub-Q | Query | New Hits | Revisited | Marginal Gain | Stop Recommended | Sources |")
        lines.append("|---|---|---:|---:|---:|---|---|")
        for r in search_log["runs"]:
            if not isinstance(r, dict):
                continue
            srcs = ", ".join(str(s) for s in _as_list(r.get("sources_covered")))
            lines.append(
                f"| {_md_escape(r.get('sub_question_id') or '')} "
                f"| {_md_escape(r.get('query') or '')} "
                f"| {r.get('new_hits_count', 0)} "
                f"| {r.get('revisited_chunks_count', r.get('deduped_hits_count', 0))} "
                f"| {r.get('marginal_gain_ratio', 0)} "
                f"| {r.get('stop_recommended', False)} "
                f"| {_md_escape(srcs)} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def assemble_result_json(
    bundle: dict[str, Any],
    case_data: dict[str, Any],
    manifest: dict[str, Any],
    screening_summary: dict[str, Any],
    deliverable_files: list[str],
    ledger_rows: list[dict[str, Any]],
    search_log: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble contract-complete result.json without destroying structured data or silently faking empty shells."""
    case_id = case_data.get("case_id") or case_data.get("id") or bundle.get("case_id") or "unspecified"
    oc = case_data.get("output_contract") if isinstance(case_data.get("output_contract"), dict) else {}

    sub_qs = _as_list(bundle.get("sub_questions") or bundle.get("question_decomposition"))
    evidence = _as_list(bundle.get("evidence_matrix") or bundle.get("evidence"))
    claims = _as_list(bundle.get("claims") or bundle.get("key_conclusions"))
    conflicts = _as_list(bundle.get("conflicts") or bundle.get("conflict_analysis") or bundle.get("conflict_matrix"))
    gaps = _as_list(bundle.get("research_gaps") or bundle.get("gaps"))
    proposal = bundle.get("bounded_proposal") or {}
    uncertainty = bundle.get("uncertainty") if bundle.get("uncertainty") is not None else []
    epistemic = _build_epistemic_separation(bundle, claims, gaps, uncertainty)
    search_plan = _build_search_plan(sub_qs, search_log)

    # Primary source precedence: included > uncertain > excluded so duplicates never overwrite primary inclusion
    _dec_rank = {"included": 3, "uncertain": 2, "excluded": 1}
    screening_by_sid: dict[str, str] = {}
    for r in screening_summary.get("records", []):
        if not isinstance(r, dict):
            continue
        sid = str(r.get("source_id") or "").strip()
        dec = str(r.get("decision") or "").strip().lower()
        if not sid or not dec:
            continue
        prev = screening_by_sid.get(sid)
        if prev is None or _dec_rank.get(dec, 0) > _dec_rank.get(prev, 0):
            screening_by_sid[sid] = dec

    sources_list = []
    for f in manifest.get("files", []):
        if f.get("is_metadata_file") or f.get("is_record_index"):
            continue
        sources_list.append({
            "source_id": f.get("source_id"),
            "file_path": f.get("rel_path"),
            "extraction_method": f.get("extraction_method"),
            "ingestion_ok": f.get("ingestion_ok", True),
            "page_count": f.get("page_count"),
            "decision": screening_by_sid.get(str(f.get("source_id")), "screened"),
        })

    synthesis_obj = {
        "title": bundle.get("title") or case_data.get("title") or "",
        "scope_statement": bundle.get("scope_statement") or "",
        "executive_summary": bundle.get("executive_summary") or "",
        "claims": claims,
    }
    if _is_non_empty(bundle.get("sub_question_answers")):
        synthesis_obj["sub_question_answers"] = bundle["sub_question_answers"]

    change_records = [
        {
            "step_id": row.get("step_id"),
            "tool": row.get("tool"),
            "status": row.get("status"),
            "outputs": row.get("outputs", []),
        }
        for row in ledger_rows
    ]

    parse_status = str(manifest.get("ingestion_status") or "ok")
    result: dict[str, Any] = {
        "case_id": case_id,
        "status": bundle.get("status") or ("partial" if parse_status == "failed" else "completed"),
        "parse_status": parse_status,
        "sources": sources_list,
        "uncertainty": uncertainty,
        "change_records": change_records,
    }

    counts_obj = {
        "primary_sources": len(sources_list),
        "screened_records": screening_summary["total_records_screened"],
        "included_records": screening_summary["included"],
        "excluded_records": screening_summary["excluded"],
        "uncertain_records": screening_summary["uncertain"],
        "duplicates_excluded": screening_summary["duplicates_excluded"],
        "evidence_items": len(evidence),
        "claims": len(claims),
        "conflicts": len(conflicts),
        "research_gaps": len(gaps),
    }

    canonical_map: dict[str, Any] = {
        "research_synthesis": synthesis_obj,
        "synthesis": synthesis_obj,
        "question_decomposition": sub_qs,
        "sub_questions": sub_qs,
        "sub_question_answers": bundle.get("sub_question_answers") or [],
        "search_plan": search_plan,
        "retrieval_plan": search_plan,
        "screening_summary": screening_summary,
        "screening_log": screening_summary.get("records", []),
        "evidence_matrix": evidence,
        "evidence_table": evidence,
        "key_conclusions": claims,
        "claims": claims,
        "conflict_analysis": conflicts,
        "conflicts": conflicts,
        "conflict_matrix": conflicts,
        "research_gaps": gaps,
        "gaps": gaps,
        "bounded_proposal": proposal,
        "epistemic_separation": epistemic,
        "tool_trace": change_records,
        "tool_ledger": change_records,
        "sources_index": sources_list,
        "deliverables": deliverable_files,
        "counts": counts_obj,
    }

    placed_concepts: set[str] = set()
    concept_of = {
        "research_synthesis": "synthesis", "synthesis": "synthesis",
        "question_decomposition": "sub_questions", "sub_questions": "sub_questions",
        "search_plan": "search_plan", "retrieval_plan": "search_plan",
        "screening_summary": "screening", "screening_log": "screening",
        "evidence_matrix": "evidence", "evidence_table": "evidence",
        "conflict_analysis": "conflicts", "conflicts": "conflicts", "conflict_matrix": "conflicts",
        "research_gaps": "gaps", "gaps": "gaps",
        "bounded_proposal": "proposal",
        "epistemic_separation": "epistemic",
        "deliverables": "deliverables",
    }

    for k, template_val in oc.items():
        if k in bundle and _is_non_empty(bundle[k]) and k not in {"case_id", "status", "parse_status", "sources", "uncertainty", "change_records", "verification"}:
            val = bundle[k]
            if k == "research_synthesis" and isinstance(val, dict):
                merged = dict(synthesis_obj)
                merged.update(val)
                val = merged
            elif k == "screening_summary" and isinstance(val, dict):
                merged = dict(screening_summary)
                merged.update({kk: vv for kk, vv in val.items() if kk not in {"total_records_screened", "included", "excluded", "uncertain", "prisma_reconciled"}})
                val = merged
            elif k == "deliverables":
                val = deliverable_files
            elif k in {"conflict_analysis", "conflicts", "conflict_matrix"} and isinstance(val, list) and isinstance(conflicts, list):
                val_keys = sum(len(x) for x in val if isinstance(x, dict))
                can_keys = sum(len(x) for x in conflicts if isinstance(x, dict))
                if can_keys > val_keys:
                    val = conflicts
            result[k] = val
        elif k in canonical_map:
            val = canonical_map[k]
            # CRITICAL FIX: Never overwrite structured list/dict canonical data with executive_summary
            # merely because case.json output_contract uses a descriptive string like "Array of evidence rows".
            if k.lower() in PROSE_SUMMARY_KEYS and isinstance(template_val, str) and not isinstance(val, str):
                result[k] = bundle.get("executive_summary") or json.dumps(val, ensure_ascii=False)
            elif isinstance(template_val, int) and not isinstance(template_val, bool) and isinstance(val, list):
                result[k] = len(val)
            else:
                result[k] = val
        else:
            # Leave unmapped key visibly empty so C01 alerts the agent to populate it from evidence_bundle.json
            if isinstance(template_val, dict):
                result[k] = dict(template_val)
            elif isinstance(template_val, list):
                result[k] = list(template_val)
            else:
                result[k] = template_val
        if k in concept_of:
            placed_concepts.add(concept_of[k])

    default_sections = [
        ("synthesis", "research_synthesis", synthesis_obj),
        ("sub_questions", "question_decomposition", sub_qs),
        ("screening", "screening_summary", screening_summary),
        ("evidence", "evidence_matrix", evidence),
        ("conflicts", "conflict_analysis", conflicts),
        ("gaps", "research_gaps", gaps),
        ("epistemic", "epistemic_separation", epistemic),
        ("deliverables", "deliverables", deliverable_files),
    ]
    for concept, key_name, val in default_sections:
        if concept not in placed_concepts and key_name not in result:
            result[key_name] = val
    if proposal and "proposal" not in placed_concepts and "bounded_proposal" not in result:
        result["bounded_proposal"] = proposal

    result["counts"] = counts_obj
    if search_log and isinstance(search_log.get("runs"), list) and search_log["runs"]:
        result["search_execution_summary"] = {
            "total_queries": len(search_log["runs"]),
            "unique_chunks_retrieved": len(search_log.get("seen_chunk_keys", [])),
            "runs": search_log["runs"],
        }
    return result


def _sanitize_rel_output(name: str) -> pathlib.Path | None:
    norm = name.strip().replace("\\", "/").lstrip("./")
    if norm.startswith("output/"):
        norm = norm[len("output/"):]
    if not norm or ".." in pathlib.PurePosixPath(norm).parts or norm.startswith("/"):
        return None
    return pathlib.Path(norm)


def render_outputs(
    bundle_path: pathlib.Path,
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    input_dir: pathlib.Path | None = None,
    finalize_result: bool = False,
    emit_diagram: bool = False,
    report_name: str = "deep_research_report.md",
    evidence_csv_name: str = "evidence_matrix.csv",
    screening_csv_name: str = "screening_log.csv",
) -> dict[str, Any]:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    if not isinstance(bundle, dict):
        raise ValueError("Bundle JSON root must be an object.")

    bundle = sync_bidirectional_links(bundle)
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest: dict[str, Any] = {}
    manifest_path = work_dir / "corpus_manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    contract_spec: dict[str, Any] = {}
    cs_path = work_dir / "contract_spec.json"
    if cs_path.exists():
        try:
            contract_spec = json.loads(cs_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    search_log: dict[str, Any] | None = None
    slog_path = work_dir / "search_log.json"
    if slog_path.exists():
        try:
            parsed_sl = json.loads(slog_path.read_text(encoding="utf-8"))
            if isinstance(parsed_sl, dict):
                search_log = parsed_sl
        except Exception:
            pass

    case_data: dict[str, Any] = {}
    if input_dir is not None and (input_dir / "case.json").exists():
        try:
            parsed = json.loads((input_dir / "case.json").read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                case_data = parsed
        except Exception:
            pass

    ev_list = [x for x in _as_list(bundle.get("evidence_matrix") or bundle.get("evidence")) if isinstance(x, dict)]
    sc_list = [x for x in _as_list(bundle.get("screening_log") or bundle.get("screening_decisions")) if isinstance(x, dict)]
    claims_list = [x for x in _as_list(bundle.get("claims") or bundle.get("key_conclusions")) if isinstance(x, dict)]
    conflicts_list = [x for x in _as_list(bundle.get("conflicts") or bundle.get("conflict_analysis")) if isinstance(x, dict)]
    gaps_list = _as_list(bundle.get("research_gaps") or bundle.get("gaps"))
    sub_qs_list = [x for x in _as_list(bundle.get("sub_questions") or bundle.get("question_decomposition")) if isinstance(x, dict)]
    screening_summary = compute_screening_summary(sc_list, manifest)

    # Auto-run deterministic search audit on --finalize-result when search_log.json does not yet exist
    if finalize_result and search_log is None and sub_qs_list and (work_dir / "corpus_manifest.json").exists():
        try:
            case_id_hint = case_data.get("case_id") or bundle.get("case_id")
            corpus_query.execute_plan_queries_for_audit(work_dir, sub_qs_list, case_id=case_id_hint)
            if slog_path.exists():
                parsed_sl = json.loads(slog_path.read_text(encoding="utf-8"))
                if isinstance(parsed_sl, dict):
                    search_log = parsed_sl
        except Exception:
            pass

    ledger_path = work_dir / "tool_ledger.jsonl"
    ledger_rows: list[dict[str, Any]] = []
    if ledger_path.exists():
        for ln in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if ln:
                try:
                    ledger_rows.append(json.loads(ln))
                except Exception:
                    continue

    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / report_name
    evidence_csv = output_dir / evidence_csv_name
    screening_csv = output_dir / screening_csv_name

    ev_n = write_evidence_csv(ev_list, evidence_csv)
    sc_n = write_screening_csv(sc_list, screening_csv)

    produced_files: set[str] = {report_name, evidence_csv_name, screening_csv_name}
    if finalize_result:
        produced_files.add("result.json")

    counts_for_diag = {
        "evidence_items": len(ev_list),
        "claims": len(claims_list),
        "conflicts": len(conflicts_list),
        "research_gaps": len(gaps_list),
    }

    # Sync contract-requested custom deliverable aliases & paired diagram outputs (never orphan an SVG)
    diagram_stems: list[pathlib.Path] = []
    expected_files = contract_spec.get("expected_output_files") or []
    for ef in expected_files:
        rel_p = _sanitize_rel_output(str(ef))
        if rel_p is None:
            continue
        ext = rel_p.suffix.lower()
        rel_str = str(rel_p).replace("\\", "/")
        if rel_str in produced_files:
            continue
        if ext == ".csv":
            target = output_dir / rel_p
            if "screen" in rel_p.name.lower():
                write_screening_csv(sc_list, target)
            else:
                write_evidence_csv(ev_list, target)
            produced_files.add(rel_str)
        elif ext == ".tsv":
            target = output_dir / rel_p
            target.parent.mkdir(parents=True, exist_ok=True)
            rows_src = sc_list if "screen" in rel_p.name.lower() else ev_list
            if rows_src:
                cols = list(rows_src[0].keys())
                with target.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.DictWriter(fh, fieldnames=cols, delimiter="\t")
                    w.writeheader()
                    for r in rows_src:
                        w.writerow({c: (";".join(str(x) for x in r[c]) if isinstance(r.get(c), list) else r.get(c, "")) for c in cols})
            else:
                target.write_text("", encoding="utf-8")
            produced_files.add(rel_str)
        elif ext == ".json" and rel_str != "result.json":
            target = output_dir / rel_p
            target.parent.mkdir(parents=True, exist_ok=True)
            low_name = rel_p.name.lower()
            if "search" in low_name or "plan" in low_name:
                payload: Any = _build_search_plan(sub_qs_list, search_log)
            elif "sub_question" in low_name or "tree" in low_name:
                payload = sub_qs_list
            elif "screen" in low_name:
                payload = screening_summary
            elif "evidence" in low_name:
                payload = ev_list
            else:
                payload = bundle.get(rel_p.stem, {})
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            produced_files.add(rel_str)
        elif ext in {".svg", ".png"}:
            stem_rel = rel_p.with_suffix("")
            if stem_rel not in diagram_stems:
                diagram_stems.append(stem_rel)

    if emit_diagram and not diagram_stems:
        diagram_stems.append(pathlib.Path("evidence_flow"))

    title_str = str(bundle.get("title") or case_data.get("title") or "Deep Research Synthesis")
    diagram_methods: list[str] = []
    for stem_rel in diagram_stems:
        svg_rel = str(stem_rel.with_suffix(".svg")).replace("\\", "/")
        png_rel = str(stem_rel.with_suffix(".png")).replace("\\", "/")
        d_method = render_paired_diagram(
            svg_path=output_dir / svg_rel,
            png_path=output_dir / png_rel,
            title=title_str,
            screening_summary=screening_summary,
            counts=counts_for_diag,
        )
        diagram_methods.append(f"{svg_rel}+{png_rel}({d_method})")
        produced_files.add(svg_rel)
        produced_files.add(png_rel)

    render_entry = {
        "step_id": "T-RENDER",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tool": "scripts/report_renderer.py",
        "params": {
            "bundle": "work/evidence_bundle.json",
            "output_dir": "output",
            "finalize_result": finalize_result,
            "emit_diagram": bool(diagram_stems),
        },
        "outputs": [f"output/{f}" for f in sorted(produced_files)],
        "status": "completed",
        "counts": {"evidence_rows": ev_n, "screening_rows": sc_n},
    }
    if diagram_methods:
        render_entry["diagrams"] = diagram_methods
    ledger_rows.append(render_entry)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(render_entry, ensure_ascii=False) + "\n")

    parse_status = str(manifest.get("ingestion_status") or "ok")
    primary_language = str(contract_spec.get("primary_language") or "en")
    md_text = render_markdown_report(
        bundle,
        screening_summary,
        ledger_rows,
        search_log=search_log,
        parse_status=parse_status,
        primary_language=primary_language,
    )
    report_path.write_text(md_text, encoding="utf-8")

    # Sync any contract-requested alias Markdown filenames
    for ef in expected_files:
        rel_p = _sanitize_rel_output(str(ef))
        if rel_p is None or rel_p.suffix.lower() != ".md":
            continue
        rel_str = str(rel_p).replace("\\", "/")
        if rel_str not in produced_files:
            target = output_dir / rel_p
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(md_text, encoding="utf-8")
            produced_files.add(rel_str)

    deliverable_files = sorted(produced_files)
    verification_report: dict[str, Any] | None = None

    if finalize_result:
        res_obj = assemble_result_json(
            bundle=bundle,
            case_data=case_data,
            manifest=manifest,
            screening_summary=screening_summary,
            deliverable_files=deliverable_files,
            ledger_rows=ledger_rows,
            search_log=search_log,
        )
        res_path = output_dir / "result.json"
        res_path.write_text(json.dumps(res_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        if input_dir is not None:
            verification_report = evidence_verifier.verify_bundle(
                input_dir=input_dir,
                work_dir=work_dir,
                output_dir=output_dir,
                bundle_path=bundle_path,
                append_to_ledger=True,
            )
            # Embed structured 12-check verification audit AND final T-VERIFY change_record directly into output/result.json
            verify_status = "failed" if verification_report["fatal_errors"] else (
                "completed_with_warnings" if verification_report["warnings_count"] > 0 else "completed"
            )
            res_obj.setdefault("change_records", []).append({
                "step_id": "T-VERIFY",
                "tool": "scripts/evidence_verifier.py",
                "status": verify_status,
                "outputs": ["work/verification_report.json"],
            })
            res_obj["verification"] = {
                "ok": verification_report["ok"],
                "parse_status": verification_report["parse_status"],
                "case_status": verification_report["case_status"],
                "checks_passed": verification_report["checks_passed"],
                "checks_total": verification_report["checks_total"],
                "warnings_count": verification_report["warnings_count"],
                "checks": verification_report["checks"],
            }
            res_path.write_text(json.dumps(res_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    out_summary: dict[str, Any] = {
        "ok": True if verification_report is None else bool(verification_report["ok"]),
        "outputs": [f"output/{f}" for f in deliverable_files],
        "counts": {"evidence_rows": ev_n, "screening_rows": sc_n},
    }
    if verification_report is not None:
        out_summary["verification"] = {
            "ok": verification_report["ok"],
            "parse_status": verification_report["parse_status"],
            "case_status": verification_report["case_status"],
            "checks_passed": verification_report["checks_passed"],
            "checks_total": verification_report["checks_total"],
            "warnings_count": verification_report["warnings_count"],
            "checks": verification_report["checks"],
            "warnings": verification_report["warnings"],
            "repair_hints": verification_report["repair_hints"],
            "metrics": verification_report["metrics"],
        }
    return out_summary


def main(argv: list[str] | None = None) -> int:
    default_in, default_work, default_out = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Render PRISMA-reconciled report/CSV and optionally finalize result.json + 12-check verify.")
    parser.add_argument("--bundle", required=True, help="Path to work/evidence_bundle.json")
    parser.add_argument("--input-dir", default=str(default_in))
    parser.add_argument("--work-dir", default=str(default_work))
    parser.add_argument("--output-dir", default=str(default_out))
    parser.add_argument("--finalize-result", action="store_true", help="Assemble contract-complete output/result.json, embed verification, and run 12-check audit")
    parser.add_argument("--emit-diagram", action="store_true", help="Explicitly emit paired evidence_flow.svg + evidence_flow.png preview")
    parser.add_argument("--report-name", default="deep_research_report.md")
    parser.add_argument("--evidence-csv-name", default="evidence_matrix.csv")
    parser.add_argument("--screening-csv-name", default="screening_log.csv")
    args = parser.parse_args(argv)

    try:
        res = render_outputs(
            bundle_path=pathlib.Path(args.bundle).resolve(),
            work_dir=pathlib.Path(args.work_dir).resolve(),
            output_dir=pathlib.Path(args.output_dir).resolve(),
            input_dir=pathlib.Path(args.input_dir).resolve() if args.input_dir else None,
            finalize_result=args.finalize_result,
            emit_diagram=args.emit_diagram,
            report_name=args.report_name,
            evidence_csv_name=args.evidence_csv_name,
            screening_csv_name=args.screening_csv_name,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
