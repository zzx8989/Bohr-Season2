#!/usr/bin/env python3
"""Unified SSOT report renderer, bidirectional link synchronizer, and result.json finalizer (pure stdlib).

From a single structured work/evidence_bundle.json:
1. Synchronizes bidirectional claims <-> evidence_matrix links (claims[].evidence_ids is canonical).
2. Computes exact screening/evidence/claim/conflict/gap counts from one source of truth.
3. Renders pipe-safe Markdown (deep_research_report.md + optional bounded_proposal.md) and CSV matrices
   (evidence_matrix.csv, screening_log.csv) with strictly relative POSIX paths (zero host/temp leaks).
4. With --finalize-result, builds contract-complete output/result.json preserving every
   case.json["output_contract"] key verbatim without redundant alias duplication, and runs
   evidence_verifier in-process in a single tool call.
"""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import sys
from datetime import datetime, timezone
from typing import Any

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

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
    for row in screening_log:
        dec = str(row.get("decision") or "uncertain").strip().lower()
        if dec in counts:
            counts[dec] += 1
        else:
            counts[dec] = counts.get(dec, 0) + 1
        reason_txt = str(row.get("reason") or "") + " " + " ".join(str(x) for x in _as_list(row.get("criteria_matched")))
        if dec == "excluded" and ("duplicate" in reason_txt.lower() or "ec1" in reason_txt.lower()):
            duplicates_excluded += 1

    msum = manifest.get("summary") or {}
    return {
        "total_records_screened": len(screening_log),
        "primary_source_files_count": msum.get("source_files_count", len(screening_log)),
        "included": counts.get("included", 0),
        "excluded": counts.get("excluded", 0),
        "uncertain": counts.get("uncertain", 0),
        "duplicates_excluded": duplicates_excluded,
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


def render_markdown_report(
    bundle: dict[str, Any],
    screening_summary: dict[str, Any],
    ledger_rows: list[dict[str, Any]],
) -> str:
    lines: list[str] = []
    title = bundle.get("title") or bundle.get("research_question") or "Deep Research & Literature Evidence Synthesis"
    case_id = bundle.get("case_id") or "unspecified"
    status = bundle.get("status") or "completed"

    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"- **Case ID**: `{case_id}`")
    lines.append(f"- **Status**: `{status}`")
    if bundle.get("scope_statement"):
        lines.append(f"- **Bounded Scope**: {bundle['scope_statement']}")
    lines.append("")

    # Section 1: Executive Bounded Synthesis
    lines.append("## 1. Executive Synthesis (Fact vs. Inference vs. Boundary)")
    lines.append("")
    if bundle.get("executive_summary"):
        lines.append(str(bundle["executive_summary"]).strip())
        lines.append("")

    claims = [x for x in _as_list(bundle.get("claims") or bundle.get("key_conclusions")) if isinstance(x, dict)]
    if claims:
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

    # Section 2: Question Decomposition DAG
    sub_qs = [x for x in _as_list(bundle.get("sub_questions") or bundle.get("question_decomposition")) if isinstance(x, dict)]
    lines.append("## 2. Research Question Decomposition & Dependency Plan")
    lines.append("")
    if sub_qs:
        lines.append("| Sub-Question ID | Question | Target Dimension | Depends On | Execution Wave | Stopping Criterion |")
        lines.append("|---|---|---|---|---|---|")
        for idx, sq in enumerate(sub_qs, start=1):
            sqid = sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}"
            qtxt = sq.get("question") or sq.get("description") or ""
            dim = sq.get("dimension") or sq.get("focus") or ""
            deps = ", ".join(str(x) for x in _as_list(sq.get("depends_on"))) or "none"
            wave = sq.get("wave") or sq.get("parallel_group") or ""
            stop = sq.get("stopping_criterion") or ""
            lines.append(f"| {_md_escape(sqid)} | {_md_escape(qtxt)} | {_md_escape(dim)} | {_md_escape(deps)} | {_md_escape(wave)} | {_md_escape(stop)} |")
        lines.append("")

    # Section 3: Search & Screening Protocol Summary
    screening = [x for x in _as_list(bundle.get("screening_log") or bundle.get("screening_decisions")) if isinstance(x, dict)]
    lines.append("## 3. Search & Screening Protocol Summary")
    lines.append("")
    lines.append(
        f"- **Total Screened Records**: {screening_summary['total_records_screened']} "
        f"(`included`: {screening_summary['included']}, `excluded`: {screening_summary['excluded']}, "
        f"`uncertain`: {screening_summary['uncertain']}, `duplicates_excluded`: {screening_summary['duplicates_excluded']}; "
        f"primary source files: {screening_summary['primary_source_files_count']})"
    )
    lines.append("")
    if screening:
        lines.append("| Record ID | Source ID | File | Decision | Criteria | Reason |")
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

    # Section 4: Exact-Source Evidence Matrix
    evidence = [x for x in _as_list(bundle.get("evidence_matrix") or bundle.get("evidence")) if isinstance(x, dict)]
    lines.append("## 4. Exact-Source Evidence Matrix")
    lines.append("")
    if evidence:
        lines.append("| Evidence ID | Sub-Q | Claims | Source & Locator | Verbatim Anchor | Extracted Finding | Strength / Boundary |")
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

    # Section 5: Conflict Attribution Matrix
    conflicts = [x for x in _as_list(bundle.get("conflicts") or bundle.get("conflict_analysis") or bundle.get("conflict_matrix")) if isinstance(x, dict)]
    lines.append("## 5. Conflicting Evidence & Applicability Attribution")
    lines.append("")
    if conflicts:
        lines.append("| Conflict ID | Axis | Side A (Evidence) | Side B (Evidence) | Resolution & Applicability Boundary |")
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
        lines.append("No direct inter-source empirical conflicts identified within the bounded corpus.")
        lines.append("")

    # Section 6: Grounded Research Gaps & Bounded Proposal
    gaps = _as_list(bundle.get("research_gaps") or bundle.get("gaps"))
    lines.append("## 6. Grounded Research Gaps, Uncertainties & Bounded Proposal")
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
        lines.append("### Bounded Prospective Proposal")
        lines.append("")
        if proposal.get("protocol_status"):
            lines.append(f"- **Protocol Status**: `{proposal['protocol_status']}`")
        if proposal.get("summary"):
            lines.append(f"- **Summary**: {proposal['summary']}")
        for key, val in proposal.items():
            if key in {"protocol_status", "summary"}:
                continue
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                cols = list(val[0].keys())
                lines.append("")
                lines.append(f"**{key}**")
                lines.append("")
                lines.append("| " + " | ".join(_md_escape(c) for c in cols) + " |")
                lines.append("|" + "|".join("---" for _ in cols) + "|")
                for item in val:
                    lines.append("| " + " | ".join(_md_escape(item.get(c, "")) for c in cols) + " |")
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

    unc = bundle.get("uncertainty")
    if unc:
        lines.append("### Explicit Uncertainties & Limitations")
        lines.append("")
        if isinstance(unc, list):
            for u in unc:
                lines.append(f"- {u}")
        elif isinstance(unc, dict):
            lines.append("```json")
            lines.append(json.dumps(unc, ensure_ascii=False, indent=2))
            lines.append("```")
        else:
            lines.append(str(unc))
        lines.append("")

    # Section 7: Reproducible Execution Ledger (relative paths only)
    lines.append("## 7. Reproducible Tool Execution Ledger")
    lines.append("")
    if ledger_rows:
        lines.append("| Step | Tool | Status | Key Outputs |")
        lines.append("|---|---|---|---|")
        for row in ledger_rows:
            outs = ", ".join(str(x) for x in _as_list(row.get("outputs")))
            lines.append(f"| {_md_escape(row.get('step_id') or '')} | {_md_escape(row.get('tool') or '')} | {_md_escape(row.get('status') or '')} | {_md_escape(outs)} |")
        lines.append("")
    else:
        lines.append("Execution ledger not found in work directory.")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def assemble_result_json(
    bundle: dict[str, Any],
    case_data: dict[str, Any],
    manifest: dict[str, Any],
    screening_summary: dict[str, Any],
    deliverable_files: list[str],
    ledger_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble contract-complete result.json with zero redundant alias duplication."""
    case_id = case_data.get("case_id") or case_data.get("id") or bundle.get("case_id") or "unspecified"
    oc = case_data.get("output_contract") if isinstance(case_data.get("output_contract"), dict) else {}

    sub_qs = _as_list(bundle.get("sub_questions") or bundle.get("question_decomposition"))
    evidence = _as_list(bundle.get("evidence_matrix") or bundle.get("evidence"))
    claims = _as_list(bundle.get("claims") or bundle.get("key_conclusions"))
    conflicts = _as_list(bundle.get("conflicts") or bundle.get("conflict_analysis") or bundle.get("conflict_matrix"))
    gaps = _as_list(bundle.get("research_gaps") or bundle.get("gaps"))
    proposal = bundle.get("bounded_proposal") or {}

    # Build primary source inventory using precedence (included > uncertain > excluded) so duplicate records never overwrite an included primary source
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
            "decision": screening_by_sid.get(str(f.get("source_id")), "screened"),
        })

    synthesis_obj = {
        "title": bundle.get("title") or case_data.get("title") or "",
        "scope_statement": bundle.get("scope_statement") or "",
        "executive_summary": bundle.get("executive_summary") or "",
        "claims": claims,
    }

    change_records = [
        {
            "step_id": row.get("step_id"),
            "tool": row.get("tool"),
            "status": row.get("status"),
            "outputs": row.get("outputs", []),
        }
        for row in ledger_rows
    ]

    result: dict[str, Any] = {
        "case_id": case_id,
        "status": bundle.get("status") or "completed",
        "sources": sources_list,
        "uncertainty": bundle.get("uncertainty") if bundle.get("uncertainty") is not None else [],
        "change_records": change_records,
    }

    # Canonical section values mapped cleanly onto either output_contract keys or standard defaults
    canonical_map: dict[str, Any] = {
        "research_synthesis": synthesis_obj,
        "synthesis": synthesis_obj,
        "question_decomposition": sub_qs,
        "sub_questions": sub_qs,
        "screening_summary": screening_summary,
        "screening_log": screening_summary.get("records", []),
        "evidence_matrix": evidence,
        "conflict_analysis": conflicts,
        "conflicts": conflicts,
        "research_gaps": gaps,
        "bounded_proposal": proposal,
        "deliverables": deliverable_files,
        "counts": {
            "primary_sources": len(sources_list),
            "screened_records": screening_summary["total_records_screened"],
            "included_records": screening_summary["included"],
            "excluded_records": screening_summary["excluded"],
            "evidence_items": len(evidence),
            "claims": len(claims),
            "conflicts": len(conflicts),
            "research_gaps": len(gaps),
        },
    }

    # First populate EVERY key requested by output_contract verbatim (no omissions, no alias duplicates)
    placed_concepts: set[str] = set()
    concept_of = {
        "research_synthesis": "synthesis", "synthesis": "synthesis",
        "question_decomposition": "sub_questions", "sub_questions": "sub_questions",
        "screening_summary": "screening", "screening_log": "screening",
        "evidence_matrix": "evidence",
        "conflict_analysis": "conflicts", "conflicts": "conflicts",
        "research_gaps": "gaps",
        "bounded_proposal": "proposal",
        "deliverables": "deliverables",
    }

    for k, template_val in oc.items():
        if k in bundle and k not in {"case_id", "status", "sources", "uncertainty", "change_records"}:
            val = bundle[k]
            if k == "research_synthesis" and isinstance(val, dict):
                merged = dict(synthesis_obj)
                merged.update(val)
                val = merged
            elif k == "screening_summary" and isinstance(val, dict):
                merged = dict(screening_summary)
                merged.update({kk: vv for kk, vv in val.items() if kk not in {"total_records_screened", "included", "excluded", "uncertain"}})
                val = merged
            elif k == "deliverables":
                val = deliverable_files
            elif k in {"conflict_analysis", "conflicts"} and isinstance(val, list) and isinstance(conflicts, list):
                # Keep whichever list carries richer structured fields (avoid thin summary overriding full side_a/side_b objects)
                val_keys = sum(len(x) for x in val if isinstance(x, dict))
                can_keys = sum(len(x) for x in conflicts if isinstance(x, dict))
                if can_keys > val_keys:
                    val = conflicts
            result[k] = val
        elif k in canonical_map:
            val = canonical_map[k]
            # Respect expected primitive type if contract asks for string/int while canonical is dict/list
            if isinstance(template_val, str) and not isinstance(val, str):
                result[k] = bundle.get("executive_summary") or json.dumps(val, ensure_ascii=False)
            elif isinstance(template_val, int) and not isinstance(template_val, bool) and isinstance(val, list):
                result[k] = len(val)
            else:
                result[k] = val
        else:
            # Preserve unknown/variant output_contract keys honestly with type-matched defaults
            if isinstance(template_val, dict):
                result[k] = dict(template_val)
            elif isinstance(template_val, list):
                result[k] = list(template_val)
            else:
                result[k] = template_val
        if k in concept_of:
            placed_concepts.add(concept_of[k])

    # Add core synthesis sections ONLY if not already placed under an output_contract alias
    default_sections = [
        ("synthesis", "research_synthesis", synthesis_obj),
        ("sub_questions", "question_decomposition", sub_qs),
        ("screening", "screening_summary", screening_summary),
        ("evidence", "evidence_matrix", evidence),
        ("conflicts", "conflict_analysis", conflicts),
        ("gaps", "research_gaps", gaps),
        ("deliverables", "deliverables", deliverable_files),
    ]
    for concept, key_name, val in default_sections:
        if concept not in placed_concepts and key_name not in result:
            result[key_name] = val
    if proposal and "proposal" not in placed_concepts and "bounded_proposal" not in result:
        result["bounded_proposal"] = proposal

    result["counts"] = canonical_map["counts"]
    return result


def render_outputs(
    bundle_path: pathlib.Path,
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    input_dir: pathlib.Path | None = None,
    finalize_result: bool = False,
    report_name: str = "deep_research_report.md",
    evidence_csv_name: str = "evidence_matrix.csv",
    screening_csv_name: str = "screening_log.csv",
) -> dict[str, Any]:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    if not isinstance(bundle, dict):
        raise ValueError("Bundle JSON root must be an object.")

    # SSOT Step 1: Sync bidirectional claims <-> evidence_matrix links and persist clean bundle
    bundle = sync_bidirectional_links(bundle)
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest: dict[str, Any] = {}
    manifest_path = work_dir / "corpus_manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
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
    screening_summary = compute_screening_summary(sc_list, manifest)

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

    render_entry = {
        "step_id": "T-RENDER",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tool": "scripts/report_renderer.py",
        "params": {"bundle": "work/evidence_bundle.json", "output_dir": "output", "finalize_result": finalize_result},
        "outputs": [f"output/{report_name}", f"output/{evidence_csv_name}", f"output/{screening_csv_name}"] + (["output/result.json"] if finalize_result else []),
        "status": "completed",
        "counts": {"evidence_rows": ev_n, "screening_rows": sc_n},
    }
    ledger_rows.append(render_entry)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(render_entry, ensure_ascii=False) + "\n")

    md_text = render_markdown_report(bundle, screening_summary, ledger_rows)
    report_path.write_text(md_text, encoding="utf-8")

    deliverable_files = sorted({report_name, evidence_csv_name, screening_csv_name} | ({"result.json"} if finalize_result else set()))
    verification_report: dict[str, Any] | None = None

    if finalize_result:
        res_obj = assemble_result_json(bundle, case_data, manifest, screening_summary, deliverable_files, ledger_rows)
        (output_dir / "result.json").write_text(json.dumps(res_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        if input_dir is not None:
            verification_report = evidence_verifier.verify_bundle(
                input_dir=input_dir,
                work_dir=work_dir,
                output_dir=output_dir,
                bundle_path=bundle_path,
                append_to_ledger=True,
            )

    out_summary: dict[str, Any] = {
        "ok": True if verification_report is None else bool(verification_report["ok"]),
        "outputs": [f"output/{f}" for f in deliverable_files],
        "counts": {"evidence_rows": ev_n, "screening_rows": sc_n},
    }
    if verification_report is not None:
        out_summary["verification"] = {
            "ok": verification_report["ok"],
            "warnings_count": verification_report["warnings_count"],
            "warnings": verification_report["warnings"],
            "repair_hints": verification_report["repair_hints"],
            "metrics": verification_report["metrics"],
        }
    return out_summary


def main(argv: list[str] | None = None) -> int:
    default_in, default_work, default_out = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Render cross-consistent report/CSV and optionally finalize result.json + verify.")
    parser.add_argument("--bundle", required=True, help="Path to work/evidence_bundle.json")
    parser.add_argument("--input-dir", default=str(default_in))
    parser.add_argument("--work-dir", default=str(default_work))
    parser.add_argument("--output-dir", default=str(default_out))
    parser.add_argument("--finalize-result", action="store_true", help="Also assemble contract-complete output/result.json and run verification in one shot")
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
