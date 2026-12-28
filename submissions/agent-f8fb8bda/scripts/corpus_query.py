#!/usr/bin/env python3
"""Pure-stdlib BM25 + regex + numeric corpus query engine with cross-subquestion deduplication and ledger logging.

Designed for large multi-page PDF / multi-source corpora (especially when
corpus_indexer.py switches to digest_mode='tiered'). Retrieves exact page and
line-numbered passages, deduplicates passages already returned to earlier
sub-questions/waves, computes marginal information gain to guide stopping
decisions, writes work/search_log.json + work/query_hits.txt, and logs every
reproducible query step to work/tool_ledger.jsonl.
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from typing import Any

PAGE_MARKER_RE = re.compile(r"^---\s*(?:PAGE|SLIDE)\s+(\d+)(?:\s*\(OCR\))?\s*---$")
NUMERIC_METRIC_RE = re.compile(
    r"(?:[-−+]?\d+(?:\.\d+)?\s*(?:%|ppm|ppb|MPa|GPa|kPa|Pa|°C|C\b|K\b|mS/cm|S/cm|mAh/cm2|mAh\s*cm|mg/cm2|wt%|vol%|nm|um|μm|mm|cm|eV|kJ|mol|cycles|h\b|hr\b|ms\b|s\b|n\s*=\s*\d+|p\s*[<≤=]\s*0\.\d+))",
    re.I,
)
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "into", "under", "over", "between", "within", "using",
    "based", "study", "studies", "paper", "what", "which", "how", "does", "not",
    "can", "will", "their", "than", "then", "also", "such", "more", "most",
}


def resolve_default_work_dir() -> pathlib.Path:
    cwd = pathlib.Path.cwd()
    if (cwd / "app" / "work").is_dir() or (cwd / "input").is_dir():
        return cwd / "app" / "work"
    if pathlib.Path("/app/work").is_dir() or pathlib.Path("/input").is_dir():
        return pathlib.Path("/app/work")
    return cwd / "app" / "work"


def tokenize(text: str) -> list[str]:
    """Bilingual (EN + CJK bigrams + scientific decimals/units) tokenizer."""
    low = text.lower()
    tokens: list[str] = []
    for tok in re.findall(r"[a-z0-9]+(?:[./_-][a-z0-9]+)*", low):
        if len(tok) >= 2 and tok not in STOPWORDS:
            tokens.append(tok)
    for seq in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(seq) == 1:
            tokens.append(seq)
        else:
            for i in range(len(seq) - 1):
                tokens.append(seq[i : i + 2])
            if len(seq) <= 4:
                tokens.append(seq)
    return tokens


def build_chunks(
    work_dir: pathlib.Path,
    manifest: dict[str, Any],
    window_lines: int = 14,
    stride: int = 7,
    source_filter: set[str] | None = None,
    include_metadata: bool = False,
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []

    def _emit_chunk(
        entry: dict[str, Any],
        sid: str,
        first_page: int | None,
        window: list[tuple[int, str, int | None]],
        is_table: bool = False,
    ) -> None:
        text = "\n".join(x[1] for x in window).strip()
        if not text:
            return
        l_start = window[0][0]
        l_end = window[-1][0]
        loc = f"Page {first_page}, L{l_start}-L{l_end}" if first_page else f"L{l_start}-L{l_end}"
        numbered_excerpt = "\n".join(f"L{x[0]}: {x[1]}" for x in window)
        toks = tokenize(text)
        chunks.append({
            "chunk_key": f"{sid}:{l_start}-{l_end}",
            "source_id": sid,
            "rel_path": entry.get("rel_path", ""),
            "page": first_page,
            "line_start": l_start,
            "line_end": l_end,
            "locator": loc,
            "text": text,
            "numbered_excerpt": numbered_excerpt,
            "tokens": toks,
            "tf": Counter(toks),
            "has_numeric": bool(NUMERIC_METRIC_RE.search(text)),
            "is_table": is_table,
        })

    for entry in manifest.get("files", []):
        role = entry.get("role", "source_document")
        if not include_metadata and (entry.get("is_metadata_file") or role == "metadata" or entry.get("is_record_index")):
            continue
        sid = str(entry.get("source_id") or "")
        if source_filter and sid.upper() not in source_filter:
            continue
        snap_rel = entry.get("snapshot_rel_path")
        if not snap_rel:
            continue
        snap_path = work_dir / snap_rel
        if not snap_path.exists():
            continue

        raw_lines: list[tuple[int, str, int | None]] = []
        current_page: int | None = None
        for idx, ln in enumerate(snap_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            m = re.match(r"^L(\d+):\s?(.*)$", ln)
            lnum = int(m.group(1)) if m else idx
            body = m.group(2) if m else ln
            pm = PAGE_MARKER_RE.match(body.strip())
            if pm:
                current_page = int(pm.group(1))
                continue
            raw_lines.append((lnum, body, current_page))

        if not raw_lines:
            continue

        # Pass 1: emit intact table blocks so headers are never severed from data rows
        table_ranges: list[tuple[int, int]] = []
        ti = 0
        n = len(raw_lines)
        while ti < n:
            s_body = raw_lines[ti][1].strip()
            if re.match(r"^\[(?:TABLE|DOCX TABLE|SHEET:)", s_body) or (s_body.startswith("|") and ti + 1 < n and raw_lines[ti + 1][1].strip().startswith("|")):
                t_start = ti
                t_page = raw_lines[ti][2]
                ti += 1
                while ti < n and raw_lines[ti][2] == t_page:
                    nxt = raw_lines[ti][1].strip()
                    if nxt.startswith("|") or (ti == t_start + 1 and nxt.startswith("|")):
                        ti += 1
                    else:
                        break
                if ti - t_start >= 2:
                    _emit_chunk(entry, sid, t_page, raw_lines[t_start:ti], is_table=True)
                    table_ranges.append((t_start, ti))
            else:
                ti += 1

        # Pass 2: sliding window over prose lines (keep within single page)
        table_line_indices = set()
        for a, b in table_ranges:
            table_line_indices.update(range(a, b))

        i = 0
        while i < n:
            if i in table_line_indices:
                i += 1
                continue
            end = min(n, i + window_lines)
            first_page = raw_lines[i][2]
            for j in range(i + 1, end):
                if raw_lines[j][2] != first_page or j in table_line_indices:
                    end = j
                    break
            window = raw_lines[i:end]
            _emit_chunk(entry, sid, first_page, window, is_table=False)
            if end >= n:
                break
            next_i = i + stride
            if next_i >= end:
                next_i = end
            i = next_i
    return chunks


def _bm25_score_chunks(
    chunks: list[dict[str, Any]],
    query_tokens: list[str],
    k1: float = 1.5,
    b: float = 0.75,
) -> list[tuple[float, dict[str, Any]]]:
    if not chunks or not query_tokens:
        return []
    n_docs = len(chunks)
    avgdl = sum(len(c["tokens"]) for c in chunks) / max(1, n_docs)
    df: Counter[str] = Counter()
    q_unique = set(query_tokens)
    for c in chunks:
        for t in q_unique:
            if c["tf"].get(t, 0) > 0:
                df[t] += 1

    scored: list[tuple[float, dict[str, Any]]] = []
    for c in chunks:
        dl = len(c["tokens"]) or 1
        score = 0.0
        for t in query_tokens:
            f = c["tf"].get(t, 0)
            if f <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[t] + 0.5) / (df[t] + 0.5))
            denom = f + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            score += idf * ((f * (k1 + 1.0)) / denom)
        if score > 0:
            scored.append((round(score, 4), c))
    scored.sort(key=lambda x: (-x[0], x[1]["source_id"], x[1]["line_start"]))
    return scored


def _topological_sort_sqs(sub_questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {}
    ordered_ids: list[str] = []
    for idx, sq in enumerate(sub_questions, start=1):
        if not isinstance(sq, dict):
            continue
        sqid = str(sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}")
        by_id[sqid] = sq
        ordered_ids.append(sqid)

    visited: set[str] = set()
    temp: set[str] = set()
    result: list[dict[str, Any]] = []

    def dfs(sqid: str) -> None:
        if sqid in visited or sqid in temp:
            return
        temp.add(sqid)
        sq = by_id[sqid]
        deps = sq.get("depends_on") or []
        if isinstance(deps, str):
            deps = [deps]
        for dep in deps:
            d = str(dep).strip()
            if d in by_id:
                dfs(d)
        temp.discard(sqid)
        visited.add(sqid)
        result.append(sq)

    for sqid in ordered_ids:
        dfs(sqid)
    return result


def run_queries(
    work_dir: pathlib.Path,
    query_specs: list[dict[str, Any]],
    top_k: int = 5,
    window_lines: int = 14,
    stride: int = 7,
    source_filter: set[str] | None = None,
    numeric_only: bool = False,
    reset_log: bool = False,
    append_hits: bool = False,
    max_output_chars: int = 36000,
) -> dict[str, Any]:
    manifest_path = work_dir / "corpus_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError("work/corpus_manifest.json not found; run corpus_indexer.py first.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    chunks = build_chunks(
        work_dir=work_dir,
        manifest=manifest,
        window_lines=window_lines,
        stride=stride,
        source_filter=source_filter,
    )
    if numeric_only:
        chunks = [c for c in chunks if c["has_numeric"]]

    log_path = work_dir / "search_log.json"
    prior_log: dict[str, Any] = {
        "schema_version": "deep-research-search-log/v2",
        "seen_chunk_keys": [],
        "chunk_origins": {},
        "runs": [],
        "batch_seq": 0,
    }
    if log_path.exists():
        try:
            loaded = json.loads(log_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prior_log = loaded
                prior_log.setdefault("chunk_origins", {})
        except Exception:
            pass

    # --reset-log clears deduplication cache ONLY, preserving monotonic query audit history in runs[]
    seen_keys: set[str] = set() if reset_log else set(prior_log.get("seen_chunk_keys", []))
    chunk_origins: dict[str, list[str]] = {} if reset_log else {
        k: list(v) for k, v in (prior_log.get("chunk_origins") or {}).items() if isinstance(v, list)
    }
    new_runs: list[dict[str, Any]] = []
    batch_seq = int(prior_log.get("batch_seq", 0)) + 1
    per_query_budget = max(2500, max_output_chars // max(1, len(query_specs)))
    hits_md_lines: list[str] = [f"# Targeted Corpus Query Hits (Batch {batch_seq:02d})", ""]

    for qspec in query_specs:
        sq_id = str(qspec.get("sub_question_id") or "SQ-ADHOC")
        qtext = str(qspec.get("query") or "").strip()
        regex_pat = str(qspec.get("regex") or "").strip()
        wave = str(qspec.get("wave") or "")

        matched_pairs: list[tuple[float, dict[str, Any]]] = []
        if regex_pat:
            rx = re.compile(regex_pat, re.I)
            for c in chunks:
                hits_in = len(rx.findall(c["text"]))
                if hits_in > 0:
                    matched_pairs.append((float(hits_in), c))
            matched_pairs.sort(key=lambda x: (-x[0], x[1]["source_id"], x[1]["line_start"]))
        else:
            q_toks = tokenize(qtext)
            matched_pairs = _bm25_score_chunks(chunks, q_toks)

        top_pairs = matched_pairs[:top_k]
        returned_hits: list[dict[str, Any]] = []
        genuinely_new = 0
        revisited_count = 0
        for score, c in top_pairs:
            ck = c["chunk_key"]
            prior_sqs = list(chunk_origins.get(ck, []))
            was_seen = ck in seen_keys
            if was_seen:
                revisited_count += 1
            else:
                genuinely_new += 1
                seen_keys.add(ck)
            origins_after = list(prior_sqs)
            if sq_id not in origins_after:
                origins_after.append(sq_id)
            chunk_origins[ck] = origins_after

            returned_hits.append({
                "chunk_key": ck,
                "score": score,
                "source_id": c["source_id"],
                "file_path": c["rel_path"],
                "page": c["page"],
                "locator": c["locator"],
                "has_numeric": c["has_numeric"],
                "is_table": c.get("is_table", False),
                "previously_seen_in": prior_sqs if was_seen else [],
                "excerpt": c["numbered_excerpt"],
            })

        overlap_ratio = round(revisited_count / len(top_pairs), 3) if top_pairs else 1.0
        marginal_gain = round(1.0 - overlap_ratio, 3) if top_pairs else 0.0
        stop_rec = (len(top_pairs) == 0) or (overlap_ratio >= 0.75)
        sources_covered = sorted({h["source_id"] for h in returned_hits})

        run_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "sub_question_id": sq_id,
            "wave": wave,
            "query": qtext or f"regex:{regex_pat}",
            "mode": "regex" if regex_pat else "bm25",
            "top_k": top_k,
            "numeric_only": numeric_only,
            "total_candidates": len(matched_pairs),
            "returned_hits_count": len(returned_hits),
            "new_hits_count": genuinely_new,
            "revisited_chunks_count": revisited_count,
            "deduped_hits_count": revisited_count,
            "marginal_gain_ratio": marginal_gain,
            "stop_recommended": stop_rec,
            "sources_covered": sources_covered,
            "hits": returned_hits,
        }
        new_runs.append(run_entry)
        prior_log.setdefault("runs", []).append(
            {k: v for k, v in run_entry.items() if k != "hits"}
            | {"hit_locators": [f"{h['source_id']}@{h['locator']}" for h in returned_hits]}
        )

        q_block: list[str] = [
            f"## [{sq_id}] Query: `{run_entry['query']}` "
            f"(returned={len(returned_hits)}, new={genuinely_new}, revisited={revisited_count}, marginal_gain={marginal_gain}, stop_recommended={stop_rec})",
            "",
        ]
        if not returned_hits:
            q_block.append("_No passages matched (record as `no_evidence_in_corpus` or broaden synonyms once if first attempt)._")
            q_block.append("")
        else:
            used_chars = sum(len(x) for x in q_block)
            for h in returned_hits:
                seen_tag = f" [previously_seen_in: {', '.join(h['previously_seen_in'])}]" if h["previously_seen_in"] else ""
                tbl_tag = " [TABLE]" if h.get("is_table") else ""
                hdr = f"### {h['source_id']} ({h['file_path']}) @ {h['locator']} [score={h['score']}]{tbl_tag}{seen_tag}"
                excerpt = h["excerpt"]
                # Apply fair per-query budget without silently chopping later sub-questions
                remaining = per_query_budget - used_chars - len(hdr) - 4
                if remaining <= 120:
                    q_block.append(f"{hdr}\n... [excerpt omitted by per-query budget; see work/{h['file_path']} snapshot] ...")
                    q_block.append("")
                    break
                if len(excerpt) > remaining and not h.get("is_table"):
                    excerpt = excerpt[:remaining] + "\n... [per-query cap reached] ..."
                q_block.append(hdr)
                q_block.append(excerpt)
                q_block.append("")
                used_chars += len(hdr) + len(excerpt) + 2
        hits_md_lines.extend(q_block)

    prior_log["seen_chunk_keys"] = sorted(seen_keys)
    prior_log["chunk_origins"] = chunk_origins
    prior_log["total_runs"] = len(prior_log.get("runs", []))
    prior_log["batch_seq"] = batch_seq
    log_path.write_text(json.dumps(prior_log, ensure_ascii=False, indent=2), encoding="utf-8")

    hits_text = "\n".join(hits_md_lines).rstrip() + "\n"
    batch_hits_path = work_dir / f"query_hits_batch_{batch_seq:02d}.txt"
    batch_hits_path.write_text(hits_text, encoding="utf-8")

    hits_path = work_dir / "query_hits.txt"
    if append_hits and hits_path.exists():
        prev_txt = hits_path.read_text(encoding="utf-8", errors="replace").rstrip()
        hits_path.write_text(prev_txt + "\n\n" + hits_text, encoding="utf-8")
    else:
        hits_path.write_text(hits_text, encoding="utf-8")

    ledger_path = work_dir / "tool_ledger.jsonl"
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "step_id": f"T-QUERY-{batch_seq:02d}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": "scripts/corpus_query.py",
            "params": {
                "queries_count": len(query_specs),
                "top_k": top_k,
                "window_lines": window_lines,
                "numeric_only": numeric_only,
                "source_filter": sorted(source_filter) if source_filter else [],
            },
            "outputs": ["work/search_log.json", f"work/query_hits_batch_{batch_seq:02d}.txt", "work/query_hits.txt"],
            "status": "completed",
            "summary": {
                "total_returned_hits": sum(r["returned_hits_count"] for r in new_runs),
                "total_new_hits": sum(r["new_hits_count"] for r in new_runs),
                "total_revisited_chunks": sum(r["revisited_chunks_count"] for r in new_runs),
                "sub_questions": [r["sub_question_id"] for r in new_runs],
            },
        }, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "search_log_path": "work/search_log.json",
        "hits_path": "work/query_hits.txt",
        "batch_hits_path": f"work/query_hits_batch_{batch_seq:02d}.txt",
        "chunks_indexed": len(chunks),
        "queries_executed": len(new_runs),
        "total_returned_hits": sum(r["returned_hits_count"] for r in new_runs),
        "total_new_hits": sum(r["new_hits_count"] for r in new_runs),
        "total_deduped_hits": sum(r["deduped_hits_count"] for r in new_runs),
        "runs": [
            {
                "sub_question_id": r["sub_question_id"],
                "query": r["query"],
                "returned_hits_count": r["returned_hits_count"],
                "new_hits_count": r["new_hits_count"],
                "revisited_chunks_count": r["revisited_chunks_count"],
                "deduped_hits_count": r["deduped_hits_count"],
                "marginal_gain_ratio": r["marginal_gain_ratio"],
                "stop_recommended": r["stop_recommended"],
                "sources_covered": r["sources_covered"],
            }
            for r in new_runs
        ],
    }


def execute_plan_queries_for_audit(
    work_dir: pathlib.Path,
    sub_questions: list[dict[str, Any]],
    case_id: str | None = None,
    top_k: int = 4,
) -> dict[str, Any] | None:
    """Persist work/research_plan.json and deterministically run each SQ's queries for reproducible audit logging."""
    sqs = _topological_sort_sqs([sq for sq in sub_questions if isinstance(sq, dict)])
    if not sqs:
        return None

    plan_path = work_dir / "research_plan.json"
    if not plan_path.exists():
        plan_obj = {
            "case_id": case_id or "unspecified",
            "generated_by": "scripts/report_renderer.py (deterministic audit replay)",
            "sub_questions": sqs,
        }
        plan_path.write_text(json.dumps(plan_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    specs: list[dict[str, Any]] = []
    for idx, sq in enumerate(sqs, start=1):
        sqid = str(sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}")
        wave = str(sq.get("wave") or "")
        q_list = sq.get("queries")
        if isinstance(q_list, list) and q_list:
            for q in q_list:
                q_str = str(q).strip()
                if q_str:
                    specs.append({"sub_question_id": sqid, "wave": wave, "query": q_str})
        elif sq.get("question"):
            specs.append({"sub_question_id": sqid, "wave": wave, "query": str(sq["question"]).strip()})

    if not specs:
        return None
    if not (work_dir / "corpus_manifest.json").exists():
        return None
    return run_queries(work_dir=work_dir, query_specs=specs, top_k=top_k)


def main(argv: list[str] | None = None) -> int:
    default_work = resolve_default_work_dir()
    parser = argparse.ArgumentParser(description="BM25/regex/numeric corpus query engine with non-hiding cross-SQ tracking.")
    parser.add_argument("--work-dir", default=str(default_work))
    parser.add_argument("--plan", default=None, help="Path to work/research_plan.json to batch-execute sub-questions in DAG order")
    parser.add_argument("--sq", default="SQ1", help="Sub-question ID for ad-hoc --query/--regex")
    parser.add_argument("--query", action="append", default=[], help="BM25 query string (repeatable; prefix 'SQ2::text' to bind SQ ID)")
    parser.add_argument("--regex", default=None, help="Regex pattern to match across chunks")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--window-lines", type=int, default=14)
    parser.add_argument("--stride", type=int, default=7)
    parser.add_argument("--source-ids", default="", help="Optional comma-separated source IDs (e.g. S01,S03)")
    parser.add_argument("--numeric-only", action="store_true", help="Restrict hits to passages containing quantitative metrics")
    parser.add_argument("--reset-log", action="store_true", help="Reset seen-chunk tracking cache while keeping monotonic runs[] audit history")
    parser.add_argument("--append-hits", action="store_true", help="Append new batch results to work/query_hits.txt instead of replacing it")
    args = parser.parse_args(argv)

    specs: list[dict[str, Any]] = []
    if args.plan:
        plan_data = json.loads(pathlib.Path(args.plan).read_text(encoding="utf-8"))
        sqs = _topological_sort_sqs(plan_data.get("sub_questions") or [])
        for idx, sq in enumerate(sqs, start=1):
            sqid = str(sq.get("sub_question_id") or sq.get("id") or f"SQ{idx}")
            wave = str(sq.get("wave") or "")
            q_list = sq.get("queries")
            if isinstance(q_list, list) and q_list:
                for q in q_list:
                    specs.append({"sub_question_id": sqid, "wave": wave, "query": str(q)})
            elif sq.get("question"):
                specs.append({"sub_question_id": sqid, "wave": wave, "query": str(sq["question"])})

    for q in args.query:
        if "::" in q:
            sq_id, qtxt = q.split("::", 1)
            specs.append({"sub_question_id": sq_id.strip(), "query": qtxt.strip()})
        else:
            specs.append({"sub_question_id": args.sq, "query": q.strip()})

    if args.regex:
        specs.append({"sub_question_id": args.sq, "regex": args.regex})

    if not specs:
        print(json.dumps({"ok": False, "error": "Provide --plan, --query, or --regex."}, ensure_ascii=False), file=sys.stderr)
        return 1

    src_filter = {s.strip().upper() for s in args.source_ids.split(",") if s.strip()} or None
    try:
        res = run_queries(
            work_dir=pathlib.Path(args.work_dir).resolve(),
            query_specs=specs,
            top_k=max(1, args.top_k),
            window_lines=max(2, args.window_lines),
            stride=max(1, args.stride),
            source_filter=src_filter,
            numeric_only=args.numeric_only,
            reset_log=args.reset_log,
            append_hits=args.append_hits,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
