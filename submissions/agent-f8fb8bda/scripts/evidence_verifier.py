#!/usr/bin/env python3
"""Non-blocking 10-check deterministic grounding, provenance, DAG, and contract verifier (pure stdlib).

Checks:
  C01_contract_coverage          - result.json validity, case_id match, 100% output_contract keys
  C02_screening_reconciliation   - 100% primary source screening, PRISMA count identity, inclusion precedence
  C03_quote_grounding            - verbatim/normalized/token anchor match against extracted source text
  C04_numeric_provenance         - measured scientific numbers in findings & claims trace back to source/anchor
  C05_pdf_page_bounds            - cited PDF page numbers within [1, page_count] and aligned with anchor page
  C06_claim_traceability_symmetry- every claim linked to >=1 valid evidence ID, 0 bidirectional asymmetry, no silent excluded-source efficacy leakage
  C07_subquestion_dag_coverage   - acyclic depends_on DAG, non-flat multi-wave plan, sub-question evidence/gap coverage
  C08_conflict_attribution       - dual-sided conflict evidence, valid axis, concrete applicability conditions (anti-handwave)
  C09_gap_and_anti_overclaim     - valid gap_origin + supporting_refs, zero global-completeness/unexecuted-experiment overclaims
  C10_hygiene_and_deliverables   - zero placeholders/temp-path leaks, expected files present, paired PNG/PDF preview for any SVG

Separates parse_status (from corpus_manifest.ingestion_status) from case_status
(determined strictly by verification checks). Non-blocking guarantee: returns
exit 0 whenever fatal_errors is empty (never aborts with exit 2 on soft warnings).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from datetime import datetime, timezone
from typing import Any

PLACEHOLDER_PATTERNS = [
    re.compile(r"\b(?:TODO|TBD|FIXME|XXX|PLACEHOLDER)\b", re.I),
    re.compile(r"\?\?\?"),
    re.compile(r"<(?:fill|insert|replace|your)[^>]*>", re.I),
]

OVERCLAIM_PATTERNS = [
    re.compile(r"\b(?:globally complete|exhaustive global search|first ever in the world|proves global novelty|experiments confirm our proposal)\b", re.I),
    re.compile(r"(?:全球唯一|已穷尽所有文献|已完成全部实验验证|证明全球首创|实验已验证该前瞻方案)"),
]

TEMP_PATH_PATTERNS = [
    re.compile(r"[A-Za-z]:\\Users\\[^\\]+\\AppData\\Local\\Temp\\", re.I),
    re.compile(r"/tmp/bohrium\w*/", re.I),
]

HANDWAVE_CONFLICT_RE = re.compile(
    r"\b(?:remains controversial|still debated|mixed results|inconclusive|further study is needed)\b|(?:尚存争议|众说纷纭|有待进一步研究)",
    re.I,
)

VALID_GAP_ORIGINS = {
    "corpus_boundary_gap",
    "methodological_gap",
    "conflicting_evidence_gap",
    "prospective_protocol_unexecuted",
}

PAGE_MARKER_RE = re.compile(r"^---\s*(?:PAGE|SLIDE)\s+(\d+)(?:\s*\(OCR\))?\s*---$")
LOCATOR_PAGE_RE = re.compile(
    r"(?:\b(?:page|pp?\.?)\s*(\d+)(?:\s*[-–]\s*(\d+))?|第\s*(\d+)\s*页)",
    re.I,
)

# Scientific measured numbers: decimals, percentages, signed negatives, or integers with scientific units
SCI_NUM_WITH_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_])([+-−–]?\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(%|ppm|ppb|MPa|GPa|kPa|Pa|°C|℃|mS/cm|S/cm|mAh/cm2|mAh\s*cm-?2|mg/cm2|wt%|vol%|nm|um|μm|mm|cm|eV|kJ/mol|kJ|mol|mV|V\b|A\b|mA|cycles|hr|hrs|hours|ms|days|weeks|months|K\b|C\b)",
    re.I,
)
SCI_DECIMAL_OR_NEG_RE = re.compile(
    r"(?<![A-Za-z0-9_./])([−–-]\d+(?:\.\d+)?|\d+\.\d+)(?![A-Za-z0-9_./])"
)
EXCLUSION_RATIONALE_RE = re.compile(
    r"\b(?:exclud\w*|out[- ]of[- ]scope|duplicate|screened out|ineligible)\b|(?:排除|重复记录|超范围|不纳入)",
    re.I,
)


def resolve_default_dirs() -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    cwd = pathlib.Path.cwd()
    if (cwd / "input").is_dir():
        return cwd / "input", cwd / "app" / "work", cwd / "app" / "output"
    if pathlib.Path("/input").is_dir():
        return pathlib.Path("/input"), pathlib.Path("/app/work"), pathlib.Path("/app/output")
    return cwd / "input", cwd / "app" / "work", cwd / "app" / "output"


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text.lower()).strip()


def _norm_num_token(raw: str) -> str:
    s = raw.replace("−", "-").replace("–", "-").replace(",", "").lstrip("+").strip()
    try:
        val = float(s)
        if val == int(val) and "." not in s:
            return str(int(val))
        return f"{val:g}"
    except Exception:
        return s


def extract_scientific_numbers(text: str) -> list[str]:
    """Extract measured numbers (decimals, percentages, negative temps, or numbers paired with scientific units)."""
    if not text:
        return []
    # Strip DOIs and version-like strings (e.g. 10.1038/..., v2.1, Section 3.2) before scanning decimals
    cleaned = re.sub(r"\b10\.\d{4,9}/\S+", " ", text)
    cleaned = re.sub(r"\b(?:Section|Sec\.|Fig\.|Figure|Table|Eq\.|v)\s*\d+(?:\.\d+)*\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\b(?:L|p\.?|pp\.?)\s*\d+(?:\s*[-–]\s*L?\d+)?\b", " ", cleaned, flags=re.I)

    found: list[str] = []
    seen: set[str] = set()
    for pat in (SCI_NUM_WITH_UNIT_RE, SCI_DECIMAL_OR_NEG_RE):
        for m in pat.finditer(cleaned):
            raw = m.group(1)
            norm = _norm_num_token(raw)
            # Skip standalone years like 2024 or 1998 unless decimal
            if "." not in raw and re.match(r"^(?:19[89]\d|20[0-3]\d)$", norm):
                continue
            if norm not in seen:
                seen.add(norm)
                found.append(norm)
    return found


def extract_all_numbers_set(text: str) -> set[str]:
    """Extract every numeric token from a reference text for provenance matching."""
    if not text:
        return set()
    nums: set[str] = set()
    for m in re.finditer(r"([+-−–]?\d+(?:,\d{3})*(?:\.\d+)?)", text):
        raw = m.group(1)
        nums.add(_norm_num_token(raw))
        # Also add positive magnitude when hyphen is a range separator (e.g. 20-30 -> 20 and 30)
        if raw.startswith(("-", "−", "–")):
            nums.add(_norm_num_token(raw[1:]))
    return nums


def load_source_texts(work_dir: pathlib.Path, manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map source_id and rel_path to raw lines, page map, numbers set, and normalized text."""
    sources: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("files", []):
        snap_rel = entry.get("snapshot_rel_path")
        raw_lines: list[str] = []
        line_pages: list[int | None] = []
        plain_text = ""
        if snap_rel:
            snap_path = work_dir / snap_rel
            if snap_path.exists():
                cur_page: int | None = None
                for ln in snap_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = re.match(r"^L\d+:\s?(.*)$", ln)
                    body = m.group(1) if m else ln
                    pm = PAGE_MARKER_RE.match(body.strip())
                    if pm:
                        cur_page = int(pm.group(1))
                    raw_lines.append(body)
                    line_pages.append(cur_page)
                plain_text = "\n".join(raw_lines)
        rec = {
            "source_id": entry.get("source_id"),
            "rel_path": entry.get("rel_path"),
            "role": entry.get("role", "metadata" if entry.get("is_metadata_file") else "source_document"),
            "is_metadata_file": bool(entry.get("is_metadata_file")),
            "is_record_index": bool(entry.get("is_record_index")),
            "page_count": entry.get("page_count"),
            "ingestion_ok": entry.get("ingestion_ok", bool(plain_text.strip())),
            "lines": raw_lines,
            "line_pages": line_pages,
            "plain_text": plain_text,
            "norm_ws": normalize_ws(plain_text),
            "norm_alnum": normalize_alnum(plain_text),
            "numbers_set": extract_all_numbers_set(plain_text),
        }
        if entry.get("source_id"):
            sources[str(entry["source_id"])] = rec
        if entry.get("rel_path"):
            sources[str(entry["rel_path"])] = rec
            sources[pathlib.Path(str(entry["rel_path"])).name] = rec
    return sources


def _find_best_line_info(query: str, src: dict[str, Any]) -> tuple[str | None, int | None]:
    lines = src["lines"]
    line_pages = src["line_pages"]
    q_tokens = set(normalize_alnum(query).split())
    if not q_tokens or not lines:
        return None, None
    best_idx = -1
    best_score = 0
    for idx, line in enumerate(lines, start=1):
        lt = set(normalize_alnum(line).split())
        score = len(q_tokens & lt)
        if score > best_score:
            best_score = score
            best_idx = idx
    if best_idx > 0 and best_score >= max(1, min(3, len(q_tokens))):
        pg = line_pages[best_idx - 1] if best_idx - 1 < len(line_pages) else None
        return f"L{best_idx}", pg
    return None, None


def verify_quote_against_source(quote: str, src: dict[str, Any]) -> dict[str, Any]:
    q = (quote or "").strip()
    if not q:
        return {"match_type": "empty_anchor", "suggested_line": None, "matched_page": None}

    q_ws = normalize_ws(q)
    if q_ws and q_ws in src["norm_ws"]:
        sline, spage = _find_best_line_info(q, src)
        return {"match_type": "verified_exact", "suggested_line": sline, "matched_page": spage}

    q_alnum = normalize_alnum(q)
    if q_alnum and len(q_alnum) >= 8 and q_alnum in src["norm_alnum"]:
        sline, spage = _find_best_line_info(q, src)
        return {"match_type": "verified_normalized", "suggested_line": sline, "matched_page": spage}

    tokens = [t for t in q_alnum.split() if len(t) >= 3 or re.match(r"^\d+(?:\.\d+)?$", t)]
    if tokens:
        hay = src["norm_alnum"]
        hit = sum(1 for t in tokens if t in hay)
        ratio = hit / len(tokens)
        if ratio >= 0.7:
            sline, spage = _find_best_line_info(q, src)
            return {
                "match_type": "verified_token_overlap",
                "overlap": round(ratio, 3),
                "suggested_line": sline,
                "matched_page": spage,
            }
        return {"match_type": "unmatched_quote", "overlap": round(ratio, 3), "suggested_line": None, "matched_page": None}

    return {"match_type": "unmatched_quote", "overlap": 0.0, "suggested_line": None, "matched_page": None}


def _scan_patterns(obj: Any, patterns: list[re.Pattern[str]], label: str, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, str):
        for pat in patterns:
            m = pat.search(obj)
            if m:
                hits.append(f"{label} ({m.group(0)!r}) at {path}")
                break
    elif isinstance(obj, dict):
        for k, v in obj.items():
            # Do not flag verifier's own diagnostic strings inside result.json["verification"]
            if k == "verification":
                continue
            hits.extend(_scan_patterns(v, patterns, label, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            hits.extend(_scan_patterns(item, patterns, label, f"{path}[{i}]"))
    return hits


def _as_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if val is None or val == "":
        return []
    return [val]


def _extract_claims(bundle_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = bundle_data.get("claims") or bundle_data.get("key_conclusions")
    if not raw and isinstance(bundle_data.get("research_synthesis"), dict):
        raw = bundle_data["research_synthesis"].get("claims") or bundle_data["research_synthesis"].get("findings")
    return [x for x in (raw or []) if isinstance(x, dict)]


def _extract_screening(bundle_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = bundle_data.get("screening_log") or bundle_data.get("screening_decisions")
    if not raw and isinstance(bundle_data.get("screening_summary"), dict):
        raw = bundle_data["screening_summary"].get("records") or bundle_data["screening_summary"].get("decisions")
    return [x for x in (raw or []) if isinstance(x, dict)]


def _extract_sub_questions(bundle_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = bundle_data.get("sub_questions") or bundle_data.get("question_decomposition")
    return [x for x in (raw or []) if isinstance(x, dict)]


def _extract_conflicts(bundle_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = bundle_data.get("conflicts") or bundle_data.get("conflict_analysis") or bundle_data.get("conflict_matrix")
    return [x for x in (raw or []) if isinstance(x, dict)]


def _extract_gaps(bundle_data: dict[str, Any]) -> list[Any]:
    raw = bundle_data.get("research_gaps") or bundle_data.get("gaps")
    return list(raw) if isinstance(raw, list) else []


def _check_dag(sub_qs: list[dict[str, Any]]) -> tuple[bool, list[str], bool]:
    """Return (has_cycle, dangling_deps, has_structure)."""
    ids = [str(sq.get("sub_question_id") or sq.get("id") or f"SQ{i}") for i, sq in enumerate(sub_qs, start=1)]
    id_set = set(ids)
    graph: dict[str, list[str]] = {}
    dangling: list[str] = []
    edges_count = 0
    waves: set[str] = set()
    for i, sq in enumerate(sub_qs, start=1):
        sqid = ids[i - 1]
        deps = [str(d).strip() for d in _as_list(sq.get("depends_on")) if str(d).strip() and str(d).strip().lower() != "none"]
        graph[sqid] = deps
        edges_count += len(deps)
        for d in deps:
            if d not in id_set:
                dangling.append(f"{sqid}->{d}")
        w = str(sq.get("wave") or sq.get("parallel_group") or "").strip()
        if w:
            waves.add(w)

    # 3-color cycle detection
    color: dict[str, int] = {k: 0 for k in ids}
    has_cycle = False

    def dfs(u: str) -> None:
        nonlocal has_cycle
        color[u] = 1
        for v in graph.get(u, []):
            if v not in color:
                continue
            if color[v] == 1:
                has_cycle = True
            elif color[v] == 0:
                dfs(v)
        color[u] = 2

    for k in ids:
        if color[k] == 0:
            dfs(k)

    has_structure = (len(sub_qs) <= 1) or (edges_count > 0) or (len(waves) >= 2)
    return has_cycle, dangling, has_structure


def _make_check(cid: str, name: str, status: str, detail: str) -> dict[str, str]:
    return {"id": cid, "name": name, "status": status, "detail": detail}


def verify_bundle(
    input_dir: pathlib.Path,
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    bundle_path: pathlib.Path | None = None,
    append_to_ledger: bool = True,
) -> dict[str, Any]:
    fatal_errors: list[str] = []
    warnings: list[str] = []
    repair_hints: list[str] = []
    checks: list[dict[str, str]] = []

    manifest_path = work_dir / "corpus_manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append(f"Could not parse corpus_manifest.json: {exc}")
    else:
        warnings.append("corpus_manifest.json not found in work_dir; run corpus_indexer.py first.")

    parse_status = str(manifest.get("ingestion_status") or "ok")
    source_map = load_source_texts(work_dir, manifest) if manifest else {}

    contract_spec: dict[str, Any] = {}
    cs_path = work_dir / "contract_spec.json"
    if cs_path.exists():
        try:
            contract_spec = json.loads(cs_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    case_path = input_dir / "case.json"
    case_data: dict[str, Any] = {}
    if case_path.exists():
        try:
            parsed = json.loads(case_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                case_data = parsed
        except Exception as exc:
            warnings.append(f"case.json parse warning: {exc}")

    result_path = output_dir / "result.json"
    result_data: dict[str, Any] | None = None
    if result_path.exists():
        try:
            parsed = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                result_data = parsed
            else:
                fatal_errors.append("output/result.json root must be a JSON object.")
        except Exception as exc:
            fatal_errors.append(f"output/result.json is invalid JSON: {exc}")
    elif bundle_path is None or not bundle_path.exists():
        fatal_errors.append("Neither output/result.json nor --bundle file exists.")

    bundle_data: dict[str, Any] = {}
    if bundle_path and bundle_path.exists():
        try:
            parsed = json.loads(bundle_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                bundle_data = parsed
        except Exception as exc:
            fatal_errors.append(f"Bundle JSON invalid: {exc}")
    elif result_data is not None:
        bundle_data = result_data

    # --- C01: Output contract coverage (with anti-empty-shell & anti-schema-echo detection) ---
    expected_case_id = case_data.get("case_id") or case_data.get("id")
    contract_coverage: float | None = None
    missing_contract_keys: list[str] = []
    empty_contract_keys: list[str] = []
    legit_empty_allowed = {"conflicts", "conflict_analysis", "conflict_matrix", "uncertain_records"}
    c01_issues: list[str] = []
    if result_data is not None:
        if expected_case_id and result_data.get("case_id") != expected_case_id:
            msg = f"result.json case_id ({result_data.get('case_id')!r}) differs from input case.json ({expected_case_id!r})."
            warnings.append(msg)
            c01_issues.append(msg)
            repair_hints.append(f"Set result.json['case_id'] = {expected_case_id!r}.")
        oc = case_data.get("output_contract")
        if isinstance(oc, dict) and oc:
            expected_keys = list(oc.keys())
            missing_contract_keys = [k for k in expected_keys if k not in result_data or result_data[k] is None]
            for k in expected_keys:
                if k in missing_contract_keys:
                    continue
                val = result_data[k]
                tval = oc[k]
                is_empty_shell = False
                if k not in legit_empty_allowed:
                    if val == {} or val == [] or (isinstance(val, str) and not val.strip()):
                        is_empty_shell = True
                    elif isinstance(val, dict) and val and all(v in ({}, [], "", None) for v in val.values()):
                        is_empty_shell = True
                    elif isinstance(tval, str) and len(tval.strip()) >= 12 and val == tval:
                        is_empty_shell = True
                if is_empty_shell:
                    empty_contract_keys.append(k)
            matched = len(expected_keys) - len(missing_contract_keys) - len(empty_contract_keys)
            contract_coverage = round(max(0, matched) / len(expected_keys), 4)
            if missing_contract_keys:
                msg = f"result.json missing/null output_contract keys: {missing_contract_keys}"
                warnings.append(msg)
                c01_issues.append(msg)
                repair_hints.append(f"Populate all original output_contract keys in result.json: {', '.join(missing_contract_keys)}.")
            if empty_contract_keys:
                msg = f"result.json has empty-shell or echoed schema description output_contract keys: {empty_contract_keys}"
                warnings.append(msg)
                c01_issues.append(msg)
                repair_hints.append(f"Populate grounded non-empty content in evidence_bundle.json for: {', '.join(empty_contract_keys)}.")
        for core_key in ("status", "sources", "uncertainty"):
            if core_key not in result_data:
                msg = f"Recommended Harbor key missing from result.json: {core_key!r}"
                warnings.append(msg)
                c01_issues.append(msg)
    else:
        c01_issues.append("result.json not yet written")
    checks.append(_make_check(
        "C01_contract_coverage",
        "Output contract, anti-empty-shell & case_id coverage",
        "fail" if fatal_errors else ("warn" if c01_issues else "pass"),
        f"coverage={contract_coverage}, missing={missing_contract_keys}, empty={empty_contract_keys}" if not c01_issues else "; ".join(c01_issues[:3]),
    ))

    # --- C02: Screening coverage & PRISMA count reconciliation ---
    primary_sources = [
        f for f in manifest.get("files", [])
        if not f.get("is_metadata_file") and not f.get("is_record_index")
    ] if manifest else []
    screening = _extract_screening(bundle_data)
    screened_refs: set[str] = set()
    _dec_rank = {"included": 3, "uncertain": 2, "excluded": 1}
    primary_decision_by_sid: dict[str, str] = {}
    for row in screening:
        sid = str(row.get("source_id") or "").strip()
        dec = str(row.get("decision") or "").strip().lower()
        if sid and dec:
            prev = primary_decision_by_sid.get(sid)
            if prev is None or _dec_rank.get(dec, 0) > _dec_rank.get(prev, 0):
                primary_decision_by_sid[sid] = dec
        for k in ("source_id", "file_path", "source_file", "record_id"):
            val = str(row.get(k) or "").strip()
            if val:
                screened_refs.add(val)
                screened_refs.add(pathlib.Path(val).name)

    unscreened_sources: list[str] = []
    for f in primary_sources:
        if f["source_id"] not in screened_refs and f["rel_path"] not in screened_refs and pathlib.Path(f["rel_path"]).name not in screened_refs:
            unscreened_sources.append(f"{f['source_id']} ({f['rel_path']})")

    c02_issues: list[str] = []
    if unscreened_sources:
        msg = f"{len(unscreened_sources)} primary input source file(s) missing explicit screening_log decision: {unscreened_sources[:5]}"
        warnings.append(msg)
        c02_issues.append(msg)
        repair_hints.append("Add an explicit included/excluded/uncertain screening_log entry with reason code for every primary input source.")

    prisma_reconciled = True
    if result_data and isinstance(result_data.get("screening_summary"), dict):
        ss = result_data["screening_summary"]
        if all(isinstance(ss.get(k), int) for k in ("total_records_screened", "included", "excluded", "uncertain")):
            if ss["total_records_screened"] != ss["included"] + ss["excluded"] + ss["uncertain"]:
                prisma_reconciled = False
                msg = "PRISMA count mismatch: screening_summary total_records_screened != included + excluded + uncertain."
                warnings.append(msg)
                c02_issues.append(msg)
    checks.append(_make_check(
        "C02_screening_reconciliation",
        "100% primary source screening & PRISMA count reconciliation",
        "warn" if c02_issues else "pass",
        f"screened={len(screening)}, primary_sources={len(primary_sources)}, unscreened={len(unscreened_sources)}, prisma_reconciled={prisma_reconciled}",
    ))

    # --- C03, C04, C05: Evidence quote grounding, numeric provenance, PDF page bounds ---
    evidence_entries = bundle_data.get("evidence_matrix") or bundle_data.get("evidence") or []
    if not isinstance(evidence_entries, list):
        evidence_entries = []

    evidence_ids: set[str] = set()
    ev_to_claims: dict[str, set[str]] = {}
    ev_by_id: dict[str, dict[str, Any]] = {}
    ev_src_by_id: dict[str, dict[str, Any] | None] = {}
    sq_covered_by_evidence: set[str] = set()

    quote_stats = {
        "verified_exact": 0,
        "verified_normalized": 0,
        "verified_token_overlap": 0,
        "unmatched_quote": 0,
        "empty_anchor": 0,
        "missing_source": 0,
    }
    quote_details: list[dict[str, Any]] = []
    numeric_mismatches: list[str] = []
    page_bound_issues: list[str] = []

    for idx, ev in enumerate(evidence_entries, start=1):
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("evidence_id") or ev.get("id") or f"E{idx:02d}")
        evidence_ids.add(eid)
        ev_by_id[eid] = ev
        sq_ref = str(ev.get("sub_question_id") or "").strip()
        if sq_ref:
            sq_covered_by_evidence.add(sq_ref)

        cids_raw = ev.get("claim_ids") or ev.get("supports_claims") or []
        if isinstance(cids_raw, str):
            cids_raw = [cids_raw]
        ev_to_claims[eid] = {str(x) for x in cids_raw if x}

        src_ref = str(ev.get("file_path") or ev.get("source_file") or ev.get("source_id") or "").strip()
        src_id = str(ev.get("source_id") or "").strip()
        src_rec = source_map.get(src_ref) or source_map.get(src_id) or (source_map.get(pathlib.Path(src_ref).name) if src_ref else None)
        ev_src_by_id[eid] = src_rec
        if source_map and src_rec is None:
            quote_stats["missing_source"] += 1
            warnings.append(f"Evidence {eid} references source not found in corpus_manifest: {src_ref or src_id!r}")
            repair_hints.append(f"Check source_id/file_path for {eid} against corpus_manifest.json.")
            continue

        if src_rec is not None:
            anchor = str(ev.get("verbatim_anchor") or ev.get("quote") or ev.get("excerpt") or ev.get("finding") or "")
            res = verify_quote_against_source(anchor, src_rec)
            mtype = res["match_type"]
            quote_stats[mtype] = quote_stats.get(mtype, 0) + 1
            if mtype in {"unmatched_quote", "empty_anchor"}:
                warnings.append(f"Evidence {eid} anchor could not be tightly matched in {src_rec['rel_path']} ({mtype}).")
                repair_hints.append(f"Copy a short verbatim phrase from {src_rec['rel_path']} into verbatim_anchor for {eid}.")
            quote_details.append({"evidence_id": eid, "source": src_rec["rel_path"], **res})

            # C04: Numeric provenance inside evidence finding vs source/anchor
            finding_txt = str(ev.get("extracted_finding") or ev.get("finding") or "")
            allowed_nums = src_rec["numbers_set"] | extract_all_numbers_set(anchor)
            for num in extract_scientific_numbers(finding_txt):
                if num not in allowed_nums:
                    msg = f"Numeric provenance mismatch in {eid}.extracted_finding: number {num!r} not found in {src_rec['rel_path']}"
                    numeric_mismatches.append(msg)
                    warnings.append(msg)
                    repair_hints.append(f"Verify number {num!r} in {eid}.extracted_finding against {src_rec['rel_path']} verbatim text.")

            # C05: PDF page bounds & page alignment
            locator_txt = str(ev.get("locator") or "")
            page_count = src_rec.get("page_count")
            for pm in LOCATOR_PAGE_RE.finditer(locator_txt):
                cited_pages = [int(g) for g in pm.groups() if g and g.isdigit()]
                for cp in cited_pages:
                    if isinstance(page_count, int) and page_count > 0 and (cp < 1 or cp > page_count):
                        msg = f"PDF page out of bounds in {eid}: cited page {cp} exceeds {src_rec['rel_path']} page_count={page_count}"
                        page_bound_issues.append(msg)
                        warnings.append(msg)
                        repair_hints.append(f"Fix locator page number for {eid} to a valid page in 1..{page_count}.")
                    elif res.get("matched_page") is not None and abs(cp - int(res["matched_page"])) > 1:
                        msg = f"PDF page drift in {eid}: locator cites Page {cp} but anchor matched Page {res['matched_page']}"
                        page_bound_issues.append(msg)
                        warnings.append(msg)
                        repair_hints.append(f"Update {eid} locator page to Page {res['matched_page']}.")

    c03_bad = quote_stats["unmatched_quote"] + quote_stats["empty_anchor"] + quote_stats["missing_source"]
    checks.append(_make_check(
        "C03_quote_grounding",
        "Verbatim anchor grounding against extracted sources",
        "warn" if c03_bad > 0 or len(evidence_entries) == 0 else "pass",
        f"exact={quote_stats['verified_exact']}, norm={quote_stats['verified_normalized']}, overlap={quote_stats['verified_token_overlap']}, bad={c03_bad}",
    ))

    # --- C06: Claim traceability, bidirectional symmetry, numeric provenance on claims, excluded leakage ---
    claims = _extract_claims(bundle_data)
    traced_claims = 0
    claim_to_evs: dict[str, set[str]] = {}
    excluded_leakage_count = 0
    corpus_count_whitelist = {
        str(len(primary_sources)),
        str(len(screening)),
        str(sum(1 for r in screening if str(r.get("decision", "")).lower() == "included")),
        str(sum(1 for r in screening if str(r.get("decision", "")).lower() == "excluded")),
    }

    for idx, cl in enumerate(claims, start=1):
        cid_label = str(cl.get("claim_id") or f"C{idx:02d}")
        stmt = str(cl.get("statement") or cl.get("claim") or "")
        refs = cl.get("evidence_ids") or cl.get("supporting_evidence_ids") or []
        if isinstance(refs, str):
            refs = [refs]
        ref_set = {str(r) for r in refs if r}
        claim_to_evs[cid_label] = ref_set
        valid_refs = [r for r in ref_set if r in evidence_ids] if evidence_ids else list(ref_set)
        if valid_refs:
            traced_claims += 1
        else:
            warnings.append(f"Claim {cid_label} has no valid linked evidence_ids.")
            repair_hints.append(f"Link {cid_label} to at least one valid evidence_id from evidence_matrix.")

        # Check numeric provenance on claims against linked evidence & sources
        if valid_refs:
            linked_nums: set[str] = set(corpus_count_whitelist)
            linked_sids: list[str] = []
            for eid in valid_refs:
                ev = ev_by_id.get(eid)
                if ev:
                    linked_nums |= extract_all_numbers_set(str(ev.get("verbatim_anchor") or ""))
                    linked_nums |= extract_all_numbers_set(str(ev.get("extracted_finding") or ""))
                    linked_nums |= extract_all_numbers_set(str(ev.get("applicability_boundary") or ""))
                    sid = str(ev.get("source_id") or "").strip()
                    if sid:
                        linked_sids.append(sid)
                srec = ev_src_by_id.get(eid)
                if srec:
                    linked_nums |= srec["numbers_set"]
            for num in extract_scientific_numbers(stmt):
                if num not in linked_nums:
                    msg = f"Numeric provenance mismatch in claim {cid_label}: number {num!r} not found in linked evidence/sources {valid_refs}"
                    numeric_mismatches.append(msg)
                    warnings.append(msg)
                    repair_hints.append(f"Verify number {num!r} in claim {cid_label} or link the exact evidence_id reporting it.")

            # Check silent excluded-source leakage into non-exclusion claims
            if linked_sids and all(primary_decision_by_sid.get(s) == "excluded" for s in linked_sids):
                if not EXCLUSION_RATIONALE_RE.search(stmt):
                    excluded_leakage_count += 1
                    warnings.append(f"Claim {cid_label} relies solely on excluded source(s) {linked_sids} without stating exclusion rationale.")
                    repair_hints.append(f"Do not support empirical efficacy claims solely with excluded sources ({cid_label}).")

    checks.append(_make_check(
        "C04_numeric_provenance",
        "Scientific number provenance in findings and claims",
        "warn" if numeric_mismatches else "pass",
        f"mismatches={len(numeric_mismatches)}",
    ))
    checks.append(_make_check(
        "C05_pdf_page_bounds",
        "PDF cited page bounds & anchor page alignment",
        "warn" if page_bound_issues else "pass",
        f"page_issues={len(page_bound_issues)}",
    ))

    claim_traceability = round(traced_claims / len(claims), 4) if claims else None
    link_asymmetry_count = 0
    if claims and evidence_entries:
        for cid_label, ev_set in claim_to_evs.items():
            for eid in ev_set:
                if eid in ev_to_claims and cid_label not in ev_to_claims[eid]:
                    link_asymmetry_count += 1
        for eid, c_set in ev_to_claims.items():
            for cid_label in c_set:
                if cid_label not in claim_to_evs or eid not in claim_to_evs[cid_label]:
                    link_asymmetry_count += 1
        if link_asymmetry_count > 0:
            warnings.append(f"Detected {link_asymmetry_count} claim<->evidence bidirectional link asymmetry(ies); run report_renderer.py --finalize-result to auto-sync.")
            repair_hints.append("Run report_renderer.py --finalize-result to reconcile evidence_matrix[].claim_ids from claims[].evidence_ids.")

    c06_warn = (claim_traceability is not None and claim_traceability < 1.0) or link_asymmetry_count > 0 or excluded_leakage_count > 0 or len(claims) == 0
    checks.append(_make_check(
        "C06_claim_traceability_symmetry",
        "Claim traceability, bidirectional link symmetry & exclusion hygiene",
        "warn" if c06_warn else "pass",
        f"claims={len(claims)}, traceability={claim_traceability}, asymmetry={link_asymmetry_count}, excluded_leakage={excluded_leakage_count}",
    ))

    # --- C07: Sub-question DAG & coverage ---
    sub_qs = _extract_sub_questions(bundle_data)
    gaps = _extract_gaps(bundle_data)
    gap_text_blob = json.dumps(gaps, ensure_ascii=False)
    search_sq_covered: set[str] = set()
    slog_path = work_dir / "search_log.json"
    if slog_path.exists():
        try:
            slog = json.loads(slog_path.read_text(encoding="utf-8"))
            for r in slog.get("runs", []):
                if isinstance(r, dict) and r.get("sub_question_id"):
                    search_sq_covered.add(str(r["sub_question_id"]))
        except Exception:
            pass

    dag_cycle = False
    dag_dangling: list[str] = []
    dag_has_structure = True
    uncovered_sqs: list[str] = []
    if sub_qs:
        dag_cycle, dag_dangling, dag_has_structure = _check_dag(sub_qs)
        if dag_cycle:
            warnings.append("Sub-question depends_on graph contains a dependency cycle.")
            repair_hints.append("Ensure sub_questions[].depends_on forms an acyclic DAG (prerequisite -> parallel -> synthesis).")
        if dag_dangling:
            warnings.append(f"Sub-question depends_on references unknown IDs: {dag_dangling}")
            repair_hints.append("Fix depends_on references in sub_questions to valid sub_question_id values.")
        if not dag_has_structure:
            warnings.append("Sub-questions are flat (no depends_on edges and <2 execution waves); add dependency ordering.")
            repair_hints.append("Specify depends_on and wave (wave_1_prerequisite -> wave_2_parallel -> wave_3_synthesis) on sub_questions.")
        for idx, sq in enumerate(sub_qs, start=1):
            sqid = str(sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}")
            if sqid not in sq_covered_by_evidence and sqid not in search_sq_covered and sqid not in gap_text_blob:
                uncovered_sqs.append(sqid)
        if uncovered_sqs:
            warnings.append(f"Sub-question(s) have no linked evidence_matrix row or explicit corpus_boundary_gap: {uncovered_sqs}")
            repair_hints.append(f"Link evidence_matrix rows or explicit no-evidence gap entries to {uncovered_sqs}.")
    else:
        warnings.append("No structured sub_questions / question_decomposition entries found.")
        repair_hints.append("Add structured sub_questions with depends_on, wave, and stopping_criterion.")

    c07_warn = (not sub_qs) or dag_cycle or bool(dag_dangling) or (not dag_has_structure) or bool(uncovered_sqs)
    checks.append(_make_check(
        "C07_subquestion_dag_coverage",
        "Sub-question DAG acyclicity, wave hierarchy & coverage",
        "warn" if c07_warn else "pass",
        f"sub_questions={len(sub_qs)}, cycle={dag_cycle}, dangling={len(dag_dangling)}, structured={dag_has_structure}, uncovered={len(uncovered_sqs)}",
    ))

    # --- C08: Conflict attribution quality (anti-handwave) ---
    conflicts = _extract_conflicts(bundle_data)
    conflict_issues: list[str] = []
    for idx, cf in enumerate(conflicts, start=1):
        cfid = str(cf.get("conflict_id") or f"CF{idx:02d}")
        sa = str(cf.get("side_a") or "").strip()
        sb = str(cf.get("side_b") or "").strip()
        axis = str(cf.get("conflict_axis") or cf.get("axis") or "").strip()
        cond = str(cf.get("applicability_conditions") or "").strip()
        res_txt = str(cf.get("resolution") or "").strip()
        if not sa or not sb:
            msg = f"Conflict {cfid} missing side_a or side_b evidence."
            conflict_issues.append(msg)
            warnings.append(msg)
        if not axis:
            msg = f"Conflict {cfid} missing conflict_axis."
            conflict_issues.append(msg)
            warnings.append(msg)
        residual_cond = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", HANDWAVE_CONFLICT_RE.sub("", cond))
        if not cond or (HANDWAVE_CONFLICT_RE.search(cond + " " + res_txt) and len(residual_cond) < 15):
            msg = f"Conflict {cfid} lacks concrete applicability_conditions or uses generic hand-waving."
            conflict_issues.append(msg)
            warnings.append(msg)
            repair_hints.append(f"State exact regime/condition boundaries in {cfid}.applicability_conditions instead of 'remains controversial'.")
    checks.append(_make_check(
        "C08_conflict_attribution",
        "Conflict dual-side evidence & condition attribution (anti-handwave)",
        "warn" if conflict_issues else "pass",
        f"conflicts={len(conflicts)}, issues={len(conflict_issues)}",
    ))

    # --- C09: Gap grounding & anti-overclaim ---
    gap_issues: list[str] = []
    for idx, g in enumerate(gaps, start=1):
        if isinstance(g, dict):
            gid = str(g.get("gap_id") or f"G{idx:02d}")
            origin = str(g.get("gap_origin") or g.get("origin") or "").strip()
            refs = _as_list(g.get("supporting_refs"))
            desc = str(g.get("description") or g.get("gap") or "")
            if origin not in VALID_GAP_ORIGINS:
                msg = f"Gap {gid} missing recognized gap_origin ({sorted(VALID_GAP_ORIGINS)})."
                gap_issues.append(msg)
                warnings.append(msg)
            if not refs and not re.search(r"\b(?:S\d+|E\d+|R\d+|SQ\d+|CF\d+)\b", desc):
                msg = f"Gap {gid} has no supporting_refs or corpus/evidence ID anchor."
                gap_issues.append(msg)
                warnings.append(msg)
                repair_hints.append(f"Anchor gap {gid} to specific source/evidence/conflict IDs in supporting_refs.")
        else:
            gap_issues.append(f"G{idx:02d} is an unstructured string without gap_origin.")
            warnings.append(f"Research gap G{idx:02d} should be a structured object with gap_origin and supporting_refs.")

    target_for_scan = result_data if result_data is not None else bundle_data
    overclaim_hits = _scan_patterns(target_for_scan, OVERCLAIM_PATTERNS, "Overclaim")
    warnings.extend(overclaim_hits[:10])
    checks.append(_make_check(
        "C09_gap_and_anti_overclaim",
        "Gap origin grounding & anti-overclaim guardrails",
        "warn" if (gap_issues or overclaim_hits) else "pass",
        f"gaps={len(gaps)}, gap_issues={len(gap_issues)}, overclaims={len(overclaim_hits)}",
    ))

    # --- C10: Hygiene, deliverables, expected files & paired SVG preview ---
    placeholder_hits = _scan_patterns(target_for_scan, PLACEHOLDER_PATTERNS, "Placeholder")
    temp_path_hits = _scan_patterns(target_for_scan, TEMP_PATH_PATTERNS, "TempPathLeak")
    warnings.extend(placeholder_hits[:10])
    warnings.extend(temp_path_hits[:5])

    output_files = sorted(str(p.relative_to(output_dir)).replace("\\", "/") for p in output_dir.rglob("*") if p.is_file()) if output_dir.exists() else []
    if not output_files:
        fatal_errors.append("No deliverable files found in output_dir.")

    # Verify paired PNG/PDF preview for every .svg output
    output_set = set(output_files)
    unpaired_svgs: list[str] = []
    for f in output_files:
        if f.lower().endswith(".svg"):
            stem = f[:-4]
            if f"{stem}.png" not in output_set and f"{stem}.pdf" not in output_set:
                unpaired_svgs.append(f)
                warnings.append(f"Diagram {f} lacks a paired rendered .png or .pdf preview.")
                repair_hints.append(f"Generate a paired rendered PNG preview ({stem}.png) alongside {f}.")

    missing_expected_files: list[str] = []
    for ef in contract_spec.get("expected_output_files", []):
        ef_norm = ef.lstrip("./").replace("\\", "/")
        if ef_norm.startswith("output/"):
            ef_norm = ef_norm[len("output/"):]
        if ef_norm not in output_set and pathlib.Path(ef_norm).name not in {pathlib.Path(x).name for x in output_set}:
            missing_expected_files.append(ef)
            warnings.append(f"Expected contract file not found in output_dir: {ef}")

    c10_warn = bool(placeholder_hits or temp_path_hits or unpaired_svgs or missing_expected_files)
    checks.append(_make_check(
        "C10_hygiene_and_deliverables",
        "Hygiene (no placeholders/leaks), deliverables & paired diagram preview",
        "fail" if not output_files else ("warn" if c10_warn else "pass"),
        f"files={len(output_files)}, placeholders={len(placeholder_hits)}, leaks={len(temp_path_hits)}, unpaired_svgs={len(unpaired_svgs)}, missing_expected={len(missing_expected_files)}",
    ))

    # --- C11: Search plan reproducibility ---
    search_runs_count = 0
    if slog_path.exists():
        try:
            slog_obj = json.loads(slog_path.read_text(encoding="utf-8"))
            if isinstance(slog_obj, dict) and isinstance(slog_obj.get("runs"), list):
                search_runs_count = len(slog_obj["runs"])
        except Exception:
            search_runs_count = 0
    sqs_with_queries = sum(
        1 for sq in sub_qs if isinstance(sq, dict) and bool(_as_list(sq.get("queries")) or sq.get("question"))
    )
    sqs_with_stop = sum(1 for sq in sub_qs if isinstance(sq, dict) and bool(str(sq.get("stopping_criterion") or "").strip()))
    c11_issues: list[str] = []
    if sqs_with_queries == 0:
        c11_issues.append("No sub_questions include executable queries or questions")
    if sqs_with_stop == 0:
        c11_issues.append("No sub_questions include stopping_criterion")
    if search_runs_count == 0:
        c11_issues.append("work/search_log.json missing or contains 0 query runs")
    if c11_issues:
        warnings.append(f"Search plan reproducibility gap: {'; '.join(c11_issues)}")
        repair_hints.append("Include queries & stopping_criterion on sub_questions and run report_renderer.py --finalize-result to emit reproducible search_log.json.")
    checks.append(_make_check(
        "C11_search_plan_reproducibility",
        "Reproducible search queries, stopping criteria & search_log.json",
        "warn" if c11_issues else "pass",
        f"sqs_with_queries={sqs_with_queries}/{len(sub_qs)}, sqs_with_stop={sqs_with_stop}/{len(sub_qs)}, search_runs={search_runs_count}",
    ))

    # --- C12: Epistemic separation (material facts / bounded inferences / undetermined) ---
    ep_obj = (result_data or {}).get("epistemic_separation") if isinstance((result_data or {}).get("epistemic_separation"), dict) else (
        bundle_data.get("epistemic_separation") if isinstance(bundle_data.get("epistemic_separation"), dict) else {}
    )
    has_facts = bool(_as_list(ep_obj.get("material_facts") or ep_obj.get("facts"))) or any(
        "fact" in str(cl.get("claim_type") or "").lower() for cl in claims
    )
    has_inf = bool(_as_list(ep_obj.get("bounded_inferences") or ep_obj.get("inferences"))) or any(
        "inference" in str(cl.get("claim_type") or "").lower() for cl in claims
    )
    has_undet = bool(_as_list(ep_obj.get("undetermined") or ep_obj.get("uncertain"))) or bool(
        _as_list(bundle_data.get("uncertainty"))
    ) or bool(gaps)
    c12_missing = [
        name for name, ok in (
            ("material_facts", has_facts),
            ("bounded_inferences", has_inf),
            ("undetermined_or_uncertainty", has_undet),
        ) if not ok
    ]
    if c12_missing:
        warnings.append(f"Epistemic separation missing category(ies): {c12_missing}")
        repair_hints.append("Add epistemic_separation ({material_facts, bounded_inferences, undetermined}) or typed claims + uncertainty.")
    checks.append(_make_check(
        "C12_epistemic_separation",
        "Explicit separation of material facts, bounded inferences & undetermined items",
        "warn" if c12_missing else "pass",
        f"facts={has_facts}, inferences={has_inf}, undetermined={has_undet}",
    ))

    # Separate parse_status vs case_status cleanly
    if fatal_errors:
        case_status = "failed"
    elif missing_contract_keys or (len(evidence_entries) == 0 and len(claims) == 0):
        case_status = "incomplete"
    elif parse_status != "ok" or (result_data and result_data.get("status") == "partial"):
        case_status = "partial"
    elif warnings:
        case_status = "complete_with_warnings"
    else:
        case_status = "complete"

    checks_passed = sum(1 for c in checks if c["status"] == "pass")
    report = {
        "schema_version": "deep-research-verification-report/v4",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "ok": len(fatal_errors) == 0,
        "parse_status": parse_status,
        "case_status": case_status,
        "checks_passed": checks_passed,
        "checks_total": len(checks),
        "checks": checks,
        "fatal_errors": fatal_errors,
        "warnings_count": len(warnings),
        "warnings": warnings,
        "repair_hints": repair_hints,
        "metrics": {
            "output_files_count": len(output_files),
            "output_files": output_files,
            "contract_coverage": contract_coverage,
            "missing_contract_keys": missing_contract_keys,
            "empty_contract_keys": empty_contract_keys,
            "search_runs_count": search_runs_count,
            "epistemic_missing": c12_missing,
            "evidence_count": len(evidence_entries),
            "quote_verification": quote_stats,
            "numeric_mismatches_count": len(numeric_mismatches),
            "pdf_page_issues_count": len(page_bound_issues),
            "claims_count": len(claims),
            "claim_traceability_rate": claim_traceability,
            "link_asymmetry_count": link_asymmetry_count,
            "excluded_leakage_count": excluded_leakage_count,
            "sub_questions_count": len(sub_qs),
            "dag_cycle": dag_cycle,
            "dag_structured": dag_has_structure,
            "uncovered_sub_questions_count": len(uncovered_sqs),
            "conflicts_count": len(conflicts),
            "conflict_issues_count": len(conflict_issues),
            "gaps_count": len(gaps),
            "gap_issues_count": len(gap_issues),
            "input_source_files_count": len(primary_sources),
            "screening_entries_count": len(screening),
            "unscreened_sources_count": len(unscreened_sources),
            "prisma_reconciled": prisma_reconciled,
            "placeholder_hits_count": len(placeholder_hits),
            "overclaim_hits_count": len(overclaim_hits),
            "temp_path_leaks_count": len(temp_path_hits),
            "unpaired_svgs_count": len(unpaired_svgs),
            "missing_expected_files_count": len(missing_expected_files),
        },
        "quote_details": quote_details,
    }

    work_dir.mkdir(parents=True, exist_ok=True)
    report_path = work_dir / "verification_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if append_to_ledger:
        ledger_path = work_dir / "tool_ledger.jsonl"
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "step_id": "T-VERIFY",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "tool": "scripts/evidence_verifier.py",
                "params": {"input_dir": "input", "work_dir": "work", "output_dir": "output"},
                "outputs": ["work/verification_report.json"],
                "status": "failed" if fatal_errors else ("completed_with_warnings" if warnings else "completed"),
                "parse_status": parse_status,
                "case_status": case_status,
                "checks_passed": f"{checks_passed}/{len(checks)}",
                "metrics": report["metrics"],
            }, ensure_ascii=False) + "\n")

    return report


def main(argv: list[str] | None = None) -> int:
    default_in, default_work, default_out = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Non-blocking 12-check grounding, provenance, and contract verifier.")
    parser.add_argument("--input-dir", default=str(default_in))
    parser.add_argument("--work-dir", default=str(default_work))
    parser.add_argument("--output-dir", default=str(default_out))
    parser.add_argument("--bundle", default=None, help="Optional structured evidence_bundle.json path")
    args = parser.parse_args(argv)

    report = verify_bundle(
        input_dir=pathlib.Path(args.input_dir).resolve(),
        work_dir=pathlib.Path(args.work_dir).resolve(),
        output_dir=pathlib.Path(args.output_dir).resolve(),
        bundle_path=pathlib.Path(args.bundle).resolve() if args.bundle else None,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
