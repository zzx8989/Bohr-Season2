#!/usr/bin/env python3
"""Single-pass corpus, PDF/text extractor, digest builder, and Harbor contract indexer (pure stdlib).

Discovers all files under input_dir, classifies metadata vs bibliographic record
indexes vs primary source documents, preserves natural source IDs (e.g. S01..S09),
extracts line-numbered UTF-8 text snapshots plus a single consolidated
work/corpus_digest.txt, detects exact/DOI/title duplicates, parses case.json
output_contract requirements, and logs relative-path entries to tool_ledger.jsonl.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".json", ".jsonl", ".yaml", ".yml",
    ".csv", ".tsv", ".bib", ".tex", ".xml", ".html", ".htm", ".rst",
    ".toml", ".ini", ".cfg", ".py", ".r", ".sql",
}

SKIP_NAMES = {".DS_Store", "Thumbs.db"}
INDEX_FILE_HINTS = {"records.csv", "records.tsv", "records.json", "records.jsonl", "index.csv", "bibliography.bib", "references.bib", "manifest.csv"}


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip = True
        elif tag.lower() in {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "section"}:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self._chunks.append(data.strip() + " ")

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def resolve_default_dirs() -> tuple[pathlib.Path, pathlib.Path]:
    """Auto-detect local sandbox (./input, ./app/work) vs container (/input, /app/work)."""
    cwd = pathlib.Path.cwd()
    if (cwd / "input").is_dir():
        return cwd / "input", cwd / "app" / "work"
    if pathlib.Path("/input").is_dir():
        return pathlib.Path("/input"), pathlib.Path("/app/work")
    return cwd / "input", cwd / "app" / "work"


def sha256_prefix(data: bytes, n: int = 16) -> str:
    return hashlib.sha256(data).hexdigest()[:n]


def normalize_title(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text.lower())


def extract_pdf_text(pdf_path: pathlib.Path) -> tuple[str, str, list[str]]:
    """Try available PDF text extractors in order without fabricating content."""
    notes: list[str] = []

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", str(pdf_path), "-"],
                capture_output=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0:
                text = proc.stdout.decode("utf-8", errors="replace").strip()
                if text:
                    return text, "pdftotext", notes
                notes.append("pdftotext returned empty text (possibly scanned PDF)")
            else:
                notes.append(f"pdftotext failed with code {proc.returncode}")
        except Exception as exc:
            notes.append(f"pdftotext exception: {exc}")

    for mod_name in ("fitz", "pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            if mod_name == "fitz":
                doc = mod.open(str(pdf_path))
                pages = [f"--- PAGE {i + 1} ---\n{page.get_text('text')}" for i, page in enumerate(doc)]
                doc.close()
                text = "\n\n".join(pages).strip()
            else:
                reader = mod.PdfReader(str(pdf_path))
                pages = [f"--- PAGE {i + 1} ---\n{(p.extract_text() or '')}" for i, p in enumerate(reader.pages)]
                text = "\n\n".join(pages).strip()
            if text:
                return text, mod_name, notes
            notes.append(f"{mod_name} extracted empty text (possibly scanned PDF)")
        except ImportError:
            continue
        except Exception as exc:
            notes.append(f"{mod_name} exception: {exc}")

    notes.append("No PDF text extractor succeeded; manual OCR or image rendering needed.")
    return "", "pdf_unavailable", notes


def extract_headings(text: str, ext: str) -> list[str]:
    headings: list[str] = []
    for i, line in enumerate(text.splitlines(), start=1):
        s = line.strip()
        if not s:
            continue
        if ext in {".md", ".markdown"} and re.match(r"^#{1,4}\s+\S", s):
            headings.append(f"L{i}: {s[:120]}")
        elif re.match(r"^---\s*PAGE\s+\d+\s*---$", s):
            headings.append(f"L{i}: {s}")
        elif re.match(r"^(?:\d+(?:\.\d+)*|[IVX]+)\.\s+[A-Z\u4e00-\u9fff]", s) and len(s) <= 100:
            headings.append(f"L{i}: {s}")
        if len(headings) >= 30:
            break
    return headings


def extract_dois_and_years(text: str) -> tuple[list[str], list[int]]:
    dois = sorted(set(re.findall(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b", text)))[:20]
    years = sorted({int(y) for y in re.findall(r"\b(19[89]\d|20[0-3]\d)\b", text)})
    return dois, years


def extract_structured_records(path: pathlib.Path, raw_text: str) -> list[dict[str, Any]]:
    """Extract bibliographic/tabular record summaries from JSON/JSONL/CSV/TSV/BibTeX files."""
    ext = path.suffix.lower()
    records: list[dict[str, Any]] = []
    if ext == ".json":
        try:
            obj = json.loads(raw_text)
        except Exception:
            return []
        candidates: list[Any] = []
        if isinstance(obj, list):
            candidates = obj
        elif isinstance(obj, dict):
            for key in ("records", "sources", "papers", "documents", "studies", "items", "literature"):
                if isinstance(obj.get(key), list):
                    candidates = obj[key]
                    break
        for idx, rec in enumerate(candidates, start=1):
            if isinstance(rec, dict):
                records.append({
                    "record_index": idx,
                    "record_id": str(rec.get("id") or rec.get("record_id") or f"R{idx:02d}"),
                    "source_id": str(rec.get("source_id") or ""),
                    "title": str(rec.get("title") or rec.get("name") or "")[:200],
                    "doi": str(rec.get("doi") or ""),
                    "year": rec.get("year"),
                    "file": str(rec.get("file") or rec.get("path") or ""),
                })
    elif ext == ".jsonl":
        for idx, line in enumerate(raw_text.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                records.append({
                    "record_index": idx,
                    "record_id": str(rec.get("id") or rec.get("record_id") or f"R{idx:02d}"),
                    "source_id": str(rec.get("source_id") or ""),
                    "title": str(rec.get("title") or rec.get("name") or "")[:200],
                    "doi": str(rec.get("doi") or ""),
                    "year": rec.get("year"),
                    "file": str(rec.get("file") or rec.get("path") or ""),
                })
    elif ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        try:
            reader = csv.DictReader(io.StringIO(raw_text), delimiter=delim)
            for idx, row in enumerate(reader, start=1):
                if idx > 500:
                    break
                lower_map = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
                rid = lower_map.get("record_id") or lower_map.get("id") or f"ROW-{idx:02d}"
                title = lower_map.get("title") or lower_map.get("paper") or lower_map.get("name") or ""
                if title or lower_map.get("doi") or lower_map.get("source_id") or lower_map.get("record_id"):
                    records.append({
                        "record_index": idx,
                        "record_id": rid,
                        "source_id": lower_map.get("source_id", ""),
                        "title": title[:200],
                        "doi": lower_map.get("doi", ""),
                        "year": lower_map.get("year", ""),
                        "file": lower_map.get("file") or lower_map.get("path") or "",
                    })
        except Exception:
            return []
    elif ext == ".bib":
        for idx, m in enumerate(re.finditer(r"@\w+\s*\{\s*([^,\s]+)\s*,([\s\S]*?)\n\}", raw_text), start=1):
            key = m.group(1)
            body = m.group(2)
            t_m = re.search(r"title\s*=\s*[\{\"](.+?)[\}\"]", body, re.I | re.S)
            y_m = re.search(r"year\s*=\s*[\{\"]?(\d{4})[\}\"]?", body, re.I)
            d_m = re.search(r"doi\s*=\s*[\{\"](.+?)[\}\"]", body, re.I)
            records.append({
                "record_index": idx,
                "record_id": key,
                "source_id": "",
                "title": re.sub(r"\s+", " ", t_m.group(1)).strip()[:200] if t_m else "",
                "doi": d_m.group(1).strip() if d_m else "",
                "year": y_m.group(1) if y_m else "",
                "file": "",
            })
    return records


def extract_contract_spec(input_dir: pathlib.Path) -> dict[str, Any]:
    """Parse case.json and summarize case_id, research prompt, output_contract, and expected files."""
    case_path = input_dir / "case.json"
    spec: dict[str, Any] = {
        "case_json_present": case_path.exists(),
        "case_id": None,
        "title": None,
        "research_question": None,
        "output_contract_keys": [],
        "output_contract_raw": None,
        "expected_output_files": [],
        "constraints": {},
        "parse_error": None,
    }
    if not case_path.exists():
        return spec

    try:
        data = json.loads(case_path.read_text(encoding="utf-8"))
    except Exception as exc:
        spec["parse_error"] = str(exc)
        return spec

    if not isinstance(data, dict):
        spec["parse_error"] = "case.json root is not a JSON object"
        return spec

    spec["case_id"] = data.get("case_id") or data.get("id")
    spec["title"] = data.get("title") or data.get("topic")
    spec["research_question"] = data.get("research_question") or data.get("question") or data.get("prompt")
    oc = data.get("output_contract")
    spec["output_contract_raw"] = oc
    if isinstance(oc, dict):
        spec["output_contract_keys"] = list(oc.keys())
        found_files: list[str] = []
        serialized = json.dumps(oc, ensure_ascii=False)
        for m in re.finditer(r"([A-Za-z0-9_./-]+\.(?:json|md|csv|tsv|txt|html|svg|png|pdf|bibtex|bib))", serialized):
            cand = m.group(1)
            if cand not in found_files:
                found_files.append(cand)
        spec["expected_output_files"] = found_files

    for key in ("constraints", "scope", "screening_rules", "search_protocol", "budget", "time_window", "rubric"):
        if key in data:
            spec["constraints"][key] = data[key]

    return spec


def _detect_natural_source_id(rel_path: str, text: str) -> str | None:
    stem = pathlib.Path(rel_path).stem
    m = re.match(r"^(S\d{1,3})(?:[_\-.]|$)", stem, re.I)
    if m:
        return m.group(1).upper()
    if rel_path.lower().endswith(".json"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and isinstance(obj.get("source_id"), str) and obj["source_id"].strip():
                return obj["source_id"].strip()
        except Exception:
            pass
    return None


def write_numbered_snapshot(text: str, out_path: pathlib.Path) -> tuple[int, str]:
    lines = text.splitlines()
    numbered = "\n".join(f"L{idx}: {line}" for idx, line in enumerate(lines, start=1))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(numbered + ("\n" if numbered else ""), encoding="utf-8")
    return len(lines), numbered


def append_ledger(ledger_path: pathlib.Path, entry: dict[str, Any]) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def index_corpus(input_dir: pathlib.Path, work_dir: pathlib.Path) -> dict[str, Any]:
    started_at = datetime.now(timezone.utc).isoformat()
    work_dir.mkdir(parents=True, exist_ok=True)
    extracted_dir = work_dir / "extracted_text"
    extracted_dir.mkdir(parents=True, exist_ok=True)

    contract_spec = extract_contract_spec(input_dir)
    (work_dir / "contract_spec.json").write_text(
        json.dumps(contract_spec, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    all_paths = sorted(p for p in input_dir.rglob("*") if p.is_file() and p.name not in SKIP_NAMES)
    all_rel_set = {str(p.relative_to(input_dir)).replace("\\", "/") for p in all_paths}

    # Pass 1: Read and decode all files, detect structured record indexes
    decoded_items: list[dict[str, Any]] = []
    hash_seen: dict[str, str] = {}
    duplicates: list[dict[str, Any]] = []
    extraction_warnings: list[str] = []

    for fpath in all_paths:
        rel = str(fpath.relative_to(input_dir)).replace("\\", "/")
        raw_bytes = fpath.read_bytes()
        h = sha256_prefix(raw_bytes)
        ext = fpath.suffix.lower()
        is_meta = rel in {"case.json", "task.md"}

        if h in hash_seen:
            duplicates.append({"type": "exact_file_hash", "file": rel, "duplicate_of": hash_seen[h], "sha256_16": h})
        else:
            hash_seen[h] = rel

        text = ""
        method = "unreadable"
        notes: list[str] = []
        if ext == ".pdf":
            text, method, notes = extract_pdf_text(fpath)
            if not text:
                extraction_warnings.append(f"{rel}: PDF text extraction empty ({'; '.join(notes)})")
        elif ext in {".html", ".htm"}:
            raw_html = raw_bytes.decode("utf-8", errors="replace")
            parser = _HTMLTextExtractor()
            parser.feed(raw_html)
            text = parser.get_text()
            method = "html_parser"
        elif ext in TEXT_EXTS:
            try:
                text = raw_bytes.decode("utf-8")
                method = "utf8_text"
            except UnicodeDecodeError:
                text = raw_bytes.decode("utf-8", errors="replace")
                method = "utf8_replace"
                notes.append("Decoded with replacement characters")
        else:
            try:
                decoded = raw_bytes.decode("utf-8")
                if "\x00" not in decoded:
                    text = decoded
                    method = "utf8_fallback"
                else:
                    method = "binary_skipped"
                    notes.append("Binary file; not decoded as text")
            except UnicodeDecodeError:
                method = "binary_skipped"
                notes.append("Binary file; not decoded as text")

        records = extract_structured_records(fpath, text) if (text and not is_meta) else []
        # Classify bibliographic record-index tables separately from primary source documents
        ref_hits = sum(
            1 for r in records
            if r.get("file") and r["file"].replace("\\", "/") in all_rel_set
        )
        non_meta_total = sum(1 for r in all_rel_set if r not in {"case.json", "task.md"})
        is_record_index = (
            not is_meta
            and non_meta_total > 1
            and (
                ref_hits >= 2
                or (fpath.name.lower() in INDEX_FILE_HINTS and len(records) >= 1)
            )
        )

        decoded_items.append({
            "fpath": fpath,
            "rel": rel,
            "ext": ext,
            "size_bytes": len(raw_bytes),
            "sha256_16": h,
            "is_meta": is_meta,
            "is_record_index": is_record_index,
            "text": text,
            "method": method,
            "notes": notes,
            "records": records,
        })

    # Map file -> source_id from any record index table first
    index_file_to_sid: dict[str, str] = {}
    for item in decoded_items:
        if item["is_record_index"]:
            for r in item["records"]:
                rf = (r.get("file") or "").replace("\\", "/").strip()
                rsid = (r.get("source_id") or "").strip()
                if rf and rsid and rf not in index_file_to_sid:
                    index_file_to_sid[rf] = rsid

    # Pass 2: Assign stable, non-colliding IDs and build snapshots + single-file corpus_digest.txt
    used_sids: set[str] = set()
    files_index: list[dict[str, Any]] = []
    all_records: list[dict[str, Any]] = []
    digest_sections: list[str] = [
        f"# Corpus Digest — {contract_spec.get('case_id') or 'unspecified'}",
        f"- **Output Contract Keys**: {json.dumps(contract_spec.get('output_contract_keys', []), ensure_ascii=False)}",
    ]
    if contract_spec.get("research_question"):
        digest_sections.append(f"- **Research Question**: {contract_spec['research_question']}")
    if contract_spec.get("constraints"):
        digest_sections.append(f"- **Input Constraints / Rules**: {json.dumps(contract_spec['constraints'], ensure_ascii=False)}")
    digest_sections.append("")

    auto_counter = 1
    for item in decoded_items:
        rel = item["rel"]
        text = item["text"]
        ext = item["ext"]
        is_meta = item["is_meta"]
        is_idx = item["is_record_index"]

        if is_meta:
            sid = f"META-{pathlib.Path(rel).stem}"
            role = "metadata"
        elif is_idx:
            sid = f"INDEX-{pathlib.Path(rel).stem}"
            role = "record_index"
        else:
            role = "source_document"
            natural = index_file_to_sid.get(rel) or _detect_natural_source_id(rel, text)
            if natural and natural not in used_sids:
                sid = natural
            else:
                while f"S{auto_counter:02d}" in used_sids:
                    auto_counter += 1
                sid = f"S{auto_counter:02d}"
                auto_counter += 1
            used_sids.add(sid)

        snapshot_rel: str | None = None
        line_count = 0
        numbered = ""
        headings: list[str] = []
        dois: list[str] = []
        years: list[int] = []

        if text:
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", rel) + ".numbered.txt"
            snap_path = extracted_dir / safe_name
            line_count, numbered = write_numbered_snapshot(text, snap_path)
            snapshot_rel = f"extracted_text/{safe_name}"
            headings = extract_headings(text, ext)
            dois, years = extract_dois_and_years(text)

            for r in item["records"]:
                r_copy = dict(r)
                r_copy["index_file"] = rel
                if not r_copy.get("source_id"):
                    r_copy["source_id"] = sid
                all_records.append(r_copy)

            # Include non-metadata files in single-file corpus_digest.txt (cap huge files cleanly)
            if not is_meta:
                digest_sections.append(f"=== [{sid}] {rel} (role={role}, lines={line_count}) ===")
                if len(numbered) <= 24000:
                    digest_sections.append(numbered)
                else:
                    n_lines = numbered.splitlines()
                    digest_sections.append("\n".join(n_lines[:120]))
                    digest_sections.append(f"... [TRUNCATED {len(n_lines) - 160} lines; read work/{snapshot_rel} for full text] ...")
                    digest_sections.append("\n".join(n_lines[-40:]))
                digest_sections.append("")

        files_index.append({
            "source_id": sid,
            "role": role,
            "rel_path": rel,
            "is_metadata_file": is_meta,
            "is_record_index": is_idx,
            "extension": ext,
            "size_bytes": item["size_bytes"],
            "sha256_16": item["sha256_16"],
            "extraction_method": item["method"],
            "line_count": line_count,
            "char_count": len(text),
            "snapshot_rel_path": snapshot_rel,
            "headings": headings,
            "dois": dois,
            "years_mentioned": years,
            "structured_record_count": len(item["records"]),
            "notes": item["notes"],
        })

    # Detect duplicate bibliographic records by DOI or normalized title
    seen_doi: dict[str, str] = {}
    seen_title: dict[str, str] = {}
    for rec in all_records:
        rid = f"{rec['index_file']}::{rec['record_id']}"
        doi_norm = (rec.get("doi") or "").strip().lower()
        t_norm = normalize_title(rec.get("title") or "")
        if doi_norm:
            if doi_norm in seen_doi:
                duplicates.append({"type": "duplicate_record_doi", "record": rid, "duplicate_of": seen_doi[doi_norm], "doi": doi_norm})
            else:
                seen_doi[doi_norm] = rid
        elif len(t_norm) >= 12:
            if t_norm in seen_title:
                duplicates.append({"type": "duplicate_record_title", "record": rid, "duplicate_of": seen_title[t_norm]})
            else:
                seen_title[t_norm] = rid

    if duplicates:
        digest_sections.insert(3, f"- **Detected Duplicates**: {json.dumps(duplicates, ensure_ascii=False)}")

    primary_sources = [f for f in files_index if f["role"] == "source_document"]
    record_index_files = [f for f in files_index if f["role"] == "record_index"]
    meta_files = [f for f in files_index if f["role"] == "metadata"]

    digest_path = work_dir / "corpus_digest.txt"
    digest_path.write_text("\n".join(digest_sections).rstrip() + "\n", encoding="utf-8")

    # Store strictly workspace-relative POSIX labels (zero host/temp absolute path leaks)
    manifest = {
        "schema_version": "deep-research-corpus-manifest/v2",
        "generated_at": started_at,
        "input_dir": "input",
        "work_dir": "work",
        "digest_rel_path": "work/corpus_digest.txt",
        "summary": {
            "total_files": len(files_index),
            "source_files_count": len(primary_sources),
            "record_index_files_count": len(record_index_files),
            "metadata_files_count": len(meta_files),
            "structured_records_count": len(all_records),
            "duplicates_detected": len(duplicates),
            "extraction_warnings_count": len(extraction_warnings),
        },
        "contract_spec_summary": {
            "case_id": contract_spec.get("case_id"),
            "output_contract_keys": contract_spec.get("output_contract_keys", []),
            "expected_output_files": contract_spec.get("expected_output_files", []),
        },
        "files": files_index,
        "structured_records": all_records,
        "duplicates": duplicates,
        "extraction_warnings": extraction_warnings,
    }

    manifest_path = work_dir / "corpus_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    append_ledger(
        work_dir / "tool_ledger.jsonl",
        {
            "step_id": "T01",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": "scripts/corpus_indexer.py",
            "params": {"input_dir": "input", "work_dir": "work"},
            "outputs": ["work/corpus_manifest.json", "work/contract_spec.json", "work/corpus_digest.txt"],
            "status": "completed_with_warnings" if extraction_warnings else "completed",
            "summary": manifest["summary"],
            "warnings": extraction_warnings,
        },
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    default_in, default_work = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Index multi-source research corpus and Harbor contract.")
    parser.add_argument("--input-dir", default=str(default_in), help="Input directory (default auto-detected)")
    parser.add_argument("--work-dir", default=str(default_work), help="Work directory (default auto-detected)")
    args = parser.parse_args(argv)

    try:
        manifest = index_corpus(pathlib.Path(args.input_dir).resolve(), pathlib.Path(args.work_dir).resolve())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps({
        "ok": True,
        "manifest_path": "work/corpus_manifest.json",
        "contract_spec_path": "work/contract_spec.json",
        "digest_path": "work/corpus_digest.txt",
        "summary": manifest["summary"],
        "contract_spec_summary": manifest["contract_spec_summary"],
        "duplicates": manifest["duplicates"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
