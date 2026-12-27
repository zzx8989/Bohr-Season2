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
    window_lines: int = 6,
    stride: int = 3,
    source_filter: set[str] | None = None,
    include_metadata: bool = False,
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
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

        i = 0
        n = len(raw_lines)
        while i < n:
            end = min(n, i + window_lines)
            # Keep chunks within a single page when possible
            first_page = raw_lines[i][2]
            for j in range(i + 1, end):
                if raw_lines[j][2] != first_page:
                    end = j
                    break
            window = raw_lines[i:end]
            text = "\n".join(x[1] for x in window).strip()
            if text:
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
                })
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
    window_lines: int = 6,
    stride: int = 3,
    source_filter: set[str] | None = None,
    numeric_only: bool = False,
    reset_log: bool = False,
    max_output_chars: int = 18000,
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
    prior_log: dict[str, Any] = {"schema_version": "deep-research-search-log/v1", "seen_chunk_keys": [], "runs": [], "batch_seq": 0}
    if log_path.exists():
        try:
            loaded = json.loads(log_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prior_log = loaded
        except Exception:
            pass

    # --reset-log clears deduplication cache ONLY, preserving monotonic query audit history in runs[]
    seen_keys: set[str] = set() if reset_log else set(prior_log.get("seen_chunk_keys", []))
    new_runs: list[dict[str, Any]] = []
    hits_md_lines: list[str] = ["# Targeted Corpus Query Hits", ""]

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

        top_k_window = matched_pairs[:top_k]
        top_k_already_seen = sum(1 for _, c in top_k_window if c["chunk_key"] in seen_keys)
        top_k_overlap_ratio = round(top_k_already_seen / len(top_k_window), 3) if top_k_window else 1.0

        top_pairs = matched_pairs[: max(1, top_k * 2)]
        new_hits: list[dict[str, Any]] = []
        deduped_count = 0
        for score, c in top_pairs:
            ck = c["chunk_key"]
            if ck in seen_keys:
                deduped_count += 1
                continue
            seen_keys.add(ck)
            new_hits.append({
                "chunk_key": ck,
                "score": score,
                "source_id": c["source_id"],
                "file_path": c["rel_path"],
                "page": c["page"],
                "locator": c["locator"],
                "has_numeric": c["has_numeric"],
                "excerpt": c["numbered_excerpt"],
            })
            if len(new_hits) >= top_k:
                break

        marginal_gain = round(1.0 - top_k_overlap_ratio, 3) if top_k_window else 0.0
        stop_rec = (len(new_hits) == 0) or (top_k_overlap_ratio >= 0.75)
        sources_covered = sorted({h["source_id"] for h in new_hits})

        run_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "sub_question_id": sq_id,
            "wave": wave,
            "query": qtext or f"regex:{regex_pat}",
            "mode": "regex" if regex_pat else "bm25",
            "top_k": top_k,
            "numeric_only": numeric_only,
            "total_candidates": len(matched_pairs),
            "new_hits_count": len(new_hits),
            "deduped_hits_count": deduped_count,
            "marginal_gain_ratio": marginal_gain,
            "stop_recommended": stop_rec,
            "sources_covered": sources_covered,
            "hits": new_hits,
        }
        new_runs.append(run_entry)
        prior_log.setdefault("runs", []).append({k: v for k, v in run_entry.items() if k != "hits"} | {"hit_locators": [f"{h['source_id']}@{h['locator']}" for h in new_hits]})

        hits_md_lines.append(
            f"## [{sq_id}] Query: `{run_entry['query']}` "
            f"(new={len(new_hits)}, deduped={deduped_count}, marginal_gain={marginal_gain}, stop_recommended={stop_rec})"
        )
        hits_md_lines.append("")
        if not new_hits:
            hits_md_lines.append("_No new unseen passages matched (record as `no_evidence_in_corpus` or broaden synonyms once if first attempt)._")
            hits_md_lines.append("")
        else:
            for h in new_hits:
                hits_md_lines.append(f"### {h['source_id']} ({h['file_path']}) @ {h['locator']} [score={h['score']}]")
                hits_md_lines.append(h["excerpt"])
                hits_md_lines.append("")

    prior_log["seen_chunk_keys"] = sorted(seen_keys)
    prior_log["total_runs"] = len(prior_log.get("runs", []))
    prior_log["batch_seq"] = int(prior_log.get("batch_seq", 0)) + 1
    log_path.write_text(json.dumps(prior_log, ensure_ascii=False, indent=2), encoding="utf-8")

    hits_text = "\n".join(hits_md_lines).rstrip() + "\n"
    if len(hits_text) > max_output_chars:
        hits_text = hits_text[:max_output_chars] + "\n... [TRUNCATED to budget; narrow --top-k or --source-ids for more] ...\n"
    hits_path = work_dir / "query_hits.txt"
    hits_path.write_text(hits_text, encoding="utf-8")

    ledger_path = work_dir / "tool_ledger.jsonl"
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "step_id": f"T-QUERY-{prior_log['batch_seq']:02d}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": "scripts/corpus_query.py",
            "params": {
                "queries_count": len(query_specs),
                "top_k": top_k,
                "numeric_only": numeric_only,
                "source_filter": sorted(source_filter) if source_filter else [],
            },
            "outputs": ["work/search_log.json", "work/query_hits.txt"],
            "status": "completed",
            "summary": {
                "total_new_hits": sum(r["new_hits_count"] for r in new_runs),
                "total_deduped_hits": sum(r["deduped_hits_count"] for r in new_runs),
                "sub_questions": [r["sub_question_id"] for r in new_runs],
            },
        }, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "search_log_path": "work/search_log.json",
        "hits_path": "work/query_hits.txt",
        "chunks_indexed": len(chunks),
        "queries_executed": len(new_runs),
        "total_new_hits": sum(r["new_hits_count"] for r in new_runs),
        "total_deduped_hits": sum(r["deduped_hits_count"] for r in new_runs),
        "runs": [
            {
                "sub_question_id": r["sub_question_id"],
                "query": r["query"],
                "new_hits_count": r["new_hits_count"],
                "deduped_hits_count": r["deduped_hits_count"],
                "marginal_gain_ratio": r["marginal_gain_ratio"],
                "stop_recommended": r["stop_recommended"],
                "sources_covered": r["sources_covered"],
            }
            for r in new_runs
        ],
    }


def main(argv: list[str] | None = None) -> int:
    default_work = resolve_default_work_dir()
    parser = argparse.ArgumentParser(description="BM25/regex/numeric corpus query engine with cross-SQ deduplication.")
    parser.add_argument("--work-dir", default=str(default_work))
    parser.add_argument("--plan", default=None, help="Path to work/research_plan.json to batch-execute sub-questions in DAG order")
    parser.add_argument("--sq", default="SQ1", help="Sub-question ID for ad-hoc --query/--regex")
    parser.add_argument("--query", action="append", default=[], help="BM25 query string (repeatable; prefix 'SQ2::text' to bind SQ ID)")
    parser.add_argument("--regex", default=None, help="Regex pattern to match across chunks")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--window-lines", type=int, default=6)
    parser.add_argument("--stride", type=int, default=3)
    parser.add_argument("--source-ids", default="", help="Optional comma-separated source IDs (e.g. S01,S03)")
    parser.add_argument("--numeric-only", action="store_true", help="Restrict hits to passages containing quantitative metrics")
    parser.add_argument("--reset-log", action="store_true", help="Ignore prior seen chunks in work/search_log.json")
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
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
