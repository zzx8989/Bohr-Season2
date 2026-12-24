#!/usr/bin/env python3
"""Non-blocking deterministic grounding, bidirectional-link, and contract verifier (pure stdlib).

Verifies:
1. result.json parseability, case_id match, and full output_contract key coverage.
2. Evidence traceability: every claim links to >=1 evidence ID; bidirectional
   claims <-> evidence_matrix symmetry; every evidence entry points to an actual
   indexed source file and verifiable verbatim anchor.
3. Corpus screening coverage: every primary source document (excluding metadata
   and bibliographic index tables like records.csv) is accounted for with an
   explicit screening decision (included / excluded / uncertain).
4. Anti-overclaim, placeholder, and host-path leak hygiene.
5. Anti-over-strictness guarantee: returns exit 0 for structurally valid
   deliverables even when soft warnings exist (NEVER aborts with exit 2 or
   forces false 'partial' downgrades).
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
    re.compile(r"\b(?:globally complete|exhaustive global search|first ever in the world|proves global novelty)\b", re.I),
    re.compile(r"(?:全球唯一|已穷尽所有文献|已完成全部实验验证|证明全球首创)"),
]

TEMP_PATH_PATTERNS = [
    re.compile(r"[A-Za-z]:\\Users\\[^\\]+\\AppData\\Local\\Temp\\", re.I),
    re.compile(r"/tmp/bohrium\w*/", re.I),
]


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


def load_source_texts(work_dir: pathlib.Path, manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map source_id and rel_path to raw lines and normalized searchable text."""
    sources: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("files", []):
        snap_rel = entry.get("snapshot_rel_path")
        raw_lines: list[str] = []
        plain_text = ""
        if snap_rel:
            snap_path = work_dir / snap_rel
            if snap_path.exists():
                for ln in snap_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = re.match(r"^L\d+:\s?(.*)$", ln)
                    raw_lines.append(m.group(1) if m else ln)
                plain_text = "\n".join(raw_lines)
        rec = {
            "source_id": entry.get("source_id"),
            "rel_path": entry.get("rel_path"),
            "role": entry.get("role", "metadata" if entry.get("is_metadata_file") else "source_document"),
            "is_metadata_file": bool(entry.get("is_metadata_file")),
            "is_record_index": bool(entry.get("is_record_index")),
            "lines": raw_lines,
            "plain_text": plain_text,
            "norm_ws": normalize_ws(plain_text),
            "norm_alnum": normalize_alnum(plain_text),
        }
        if entry.get("source_id"):
            sources[str(entry["source_id"])] = rec
        if entry.get("rel_path"):
            sources[str(entry["rel_path"])] = rec
            sources[pathlib.Path(str(entry["rel_path"])).name] = rec
    return sources


def _find_best_line(query: str, lines: list[str]) -> str | None:
    q_tokens = set(normalize_alnum(query).split())
    if not q_tokens or not lines:
        return None
    best_idx = -1
    best_score = 0
    for idx, line in enumerate(lines, start=1):
        lt = set(normalize_alnum(line).split())
        score = len(q_tokens & lt)
        if score > best_score:
            best_score = score
            best_idx = idx
    return f"L{best_idx}" if best_idx > 0 and best_score >= max(1, min(3, len(q_tokens))) else None


def verify_quote_against_source(quote: str, src: dict[str, Any]) -> dict[str, Any]:
    q = (quote or "").strip()
    if not q:
        return {"match_type": "empty_anchor", "suggested_line": None}

    q_ws = normalize_ws(q)
    if q_ws and q_ws in src["norm_ws"]:
        return {"match_type": "verified_exact", "suggested_line": _find_best_line(q, src["lines"])}

    q_alnum = normalize_alnum(q)
    if q_alnum and len(q_alnum) >= 8 and q_alnum in src["norm_alnum"]:
        return {"match_type": "verified_normalized", "suggested_line": _find_best_line(q, src["lines"])}

    tokens = [t for t in q_alnum.split() if len(t) >= 3 or re.match(r"^\d+(?:\.\d+)?$", t)]
    if tokens:
        hay = src["norm_alnum"]
        hit = sum(1 for t in tokens if t in hay)
        ratio = hit / len(tokens)
        if ratio >= 0.7:
            return {"match_type": "verified_token_overlap", "overlap": round(ratio, 3), "suggested_line": _find_best_line(q, src["lines"])}
        return {"match_type": "unmatched_quote", "overlap": round(ratio, 3), "suggested_line": None}

    return {"match_type": "unmatched_quote", "overlap": 0.0, "suggested_line": None}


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
            hits.extend(_scan_patterns(v, patterns, label, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            hits.extend(_scan_patterns(item, patterns, label, f"{path}[{i}]"))
    return hits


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

    manifest_path = work_dir / "corpus_manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            warnings.append(f"Could not parse corpus_manifest.json: {exc}")
    else:
        warnings.append("corpus_manifest.json not found in work_dir; run corpus_indexer.py first.")

    source_map = load_source_texts(work_dir, manifest) if manifest else {}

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

    # 1. Output contract check
    expected_case_id = case_data.get("case_id") or case_data.get("id")
    contract_coverage: float | None = None
    missing_contract_keys: list[str] = []
    if result_data is not None:
        if expected_case_id and result_data.get("case_id") != expected_case_id:
            warnings.append(f"result.json case_id ({result_data.get('case_id')!r}) differs from input case.json ({expected_case_id!r}).")
            repair_hints.append(f"Set result.json['case_id'] = {expected_case_id!r}.")
        oc = case_data.get("output_contract")
        if isinstance(oc, dict) and oc:
            expected_keys = list(oc.keys())
            missing_contract_keys = [k for k in expected_keys if k not in result_data]
            matched = len(expected_keys) - len(missing_contract_keys)
            contract_coverage = round(matched / len(expected_keys), 4)
            if missing_contract_keys:
                warnings.append(f"result.json missing output_contract keys: {missing_contract_keys}")
                repair_hints.append(f"Populate all original output_contract keys in result.json: {', '.join(missing_contract_keys)}.")
        for core_key in ("status", "sources", "uncertainty"):
            if core_key not in result_data:
                warnings.append(f"Recommended Harbor key missing from result.json: {core_key!r}")

    # 2. Evidence grounding check
    evidence_entries = bundle_data.get("evidence_matrix") or bundle_data.get("evidence") or []
    if not isinstance(evidence_entries, list):
        evidence_entries = []

    evidence_ids: set[str] = set()
    ev_to_claims: dict[str, set[str]] = {}
    quote_stats = {
        "verified_exact": 0,
        "verified_normalized": 0,
        "verified_token_overlap": 0,
        "unmatched_quote": 0,
        "empty_anchor": 0,
        "missing_source": 0,
    }
    quote_details: list[dict[str, Any]] = []

    for idx, ev in enumerate(evidence_entries, start=1):
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("evidence_id") or ev.get("id") or f"E{idx:02d}")
        evidence_ids.add(eid)
        cids_raw = ev.get("claim_ids") or ev.get("supports_claims") or []
        if isinstance(cids_raw, str):
            cids_raw = [cids_raw]
        ev_to_claims[eid] = {str(x) for x in cids_raw if x}

        src_ref = str(ev.get("file_path") or ev.get("source_file") or ev.get("source_id") or "").strip()
        src_id = str(ev.get("source_id") or "").strip()
        src_rec = source_map.get(src_ref) or source_map.get(src_id) or (source_map.get(pathlib.Path(src_ref).name) if src_ref else None)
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

    # 3. Claim traceability & bidirectional symmetry check
    claims = _extract_claims(bundle_data)
    traced_claims = 0
    claim_to_evs: dict[str, set[str]] = {}
    for idx, cl in enumerate(claims, start=1):
        cid_label = str(cl.get("claim_id") or f"C{idx:02d}")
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

    # 4. Screening coverage against PRIMARY source documents ONLY (skip metadata and bibliographic index files)
    primary_sources = [
        f for f in manifest.get("files", [])
        if not f.get("is_metadata_file") and not f.get("is_record_index")
    ] if manifest else []
    screening = _extract_screening(bundle_data)
    screened_refs: set[str] = set()
    for row in screening:
        for k in ("source_id", "file_path", "source_file", "record_id"):
            val = str(row.get(k) or "").strip()
            if val:
                screened_refs.add(val)
                screened_refs.add(pathlib.Path(val).name)

    unscreened_sources: list[str] = []
    for f in primary_sources:
        if f["source_id"] not in screened_refs and f["rel_path"] not in screened_refs and pathlib.Path(f["rel_path"]).name not in screened_refs:
            unscreened_sources.append(f"{f['source_id']} ({f['rel_path']})")
    if unscreened_sources:
        warnings.append(f"{len(unscreened_sources)} primary input source file(s) missing explicit screening_log decision: {unscreened_sources[:5]}")
        repair_hints.append("Add an explicit included/excluded/uncertain screening_log entry with reason code for every primary input source.")

    # 5. Hygiene scans (placeholders, overclaims, host/temp path leaks)
    target_for_scan = result_data if result_data is not None else bundle_data
    placeholder_hits = _scan_patterns(target_for_scan, PLACEHOLDER_PATTERNS, "Placeholder")
    overclaim_hits = _scan_patterns(target_for_scan, OVERCLAIM_PATTERNS, "Overclaim")
    temp_path_hits = _scan_patterns(target_for_scan, TEMP_PATH_PATTERNS, "TempPathLeak")
    warnings.extend(placeholder_hits[:10])
    warnings.extend(overclaim_hits[:10])
    warnings.extend(temp_path_hits[:5])

    # 6. Output file check
    output_files = sorted(str(p.relative_to(output_dir)).replace("\\", "/") for p in output_dir.rglob("*") if p.is_file()) if output_dir.exists() else []
    if not output_files:
        fatal_errors.append("No deliverable files found in output_dir.")

    report = {
        "schema_version": "deep-research-verification-report/v2",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "ok": len(fatal_errors) == 0,
        "fatal_errors": fatal_errors,
        "warnings_count": len(warnings),
        "warnings": warnings,
        "repair_hints": repair_hints,
        "metrics": {
            "output_files_count": len(output_files),
            "output_files": output_files,
            "contract_coverage": contract_coverage,
            "missing_contract_keys": missing_contract_keys,
            "evidence_count": len(evidence_entries),
            "quote_verification": quote_stats,
            "claims_count": len(claims),
            "claim_traceability_rate": claim_traceability,
            "link_asymmetry_count": link_asymmetry_count,
            "input_source_files_count": len(primary_sources),
            "screening_entries_count": len(screening),
            "unscreened_sources_count": len(unscreened_sources),
            "placeholder_hits_count": len(placeholder_hits),
            "overclaim_hits_count": len(overclaim_hits),
            "temp_path_leaks_count": len(temp_path_hits),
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
                "metrics": report["metrics"],
            }, ensure_ascii=False) + "\n")

    return report


def main(argv: list[str] | None = None) -> int:
    default_in, default_work, default_out = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Non-blocking grounding and output_contract verifier.")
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
