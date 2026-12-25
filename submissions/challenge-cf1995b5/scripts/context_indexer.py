#!/usr/bin/env python3
"""Stage 1 single-pass input & scientific source indexer (pure Python stdlib).

Reads /input (or ./input) including case.json, task.md, scientific sources
(Markdown, text, JSON/JSONL, CSV/TSV, BibTeX, HTML, and raw PDFs via preinstalled
CLI/Python readers when available) plus organizer prospective resource/price/booking
contracts. Emits:
  - <work_dir>/plan_context_digest.txt  (single line-numbered digest for 1-read grounding)
  - <work_dir>/contract_spec.json       (machine-readable output_contract & file inventory)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

TEXT_EXTS = {
    ".md",
    ".txt",
    ".json",
    ".jsonl",
    ".csv",
    ".tsv",
    ".yaml",
    ".yml",
    ".bib",
    ".tex",
    ".html",
    ".htm",
    ".py",
    ".sh",
    ".cfg",
    ".ini",
    ".toml",
}

CONTRACT_HINT_KEYWORDS = (
    "budget",
    "price",
    "pricing",
    "cost",
    "quote",
    "booking",
    "schedule",
    "equipment",
    "instrument",
    "reagent",
    "resource",
    "domain",
    "parameter",
    "constraint",
    "inventory",
    "catalog",
    "compute",
    "quota",
)


def resolve_default_dirs() -> tuple[pathlib.Path, pathlib.Path]:
    cwd = pathlib.Path.cwd()
    if (cwd / "input").exists():
        return cwd / "input", cwd / "app" / "work"
    return pathlib.Path("/input"), pathlib.Path("/app/work")


def strip_html(raw: str) -> str:
    cleaned = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
    cleaned = re.sub(r"(?s)<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def extract_pdf_text(pdf_path: pathlib.Path) -> tuple[str, str, str]:
    """Try preinstalled PDF text tools/libraries without fabricating content."""
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", str(pdf_path), "-"],
                capture_output=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0:
                text = proc.stdout.decode("utf-8", errors="replace").strip()
                if text:
                    return text, "ok", "pdftotext"
                return "", "pdf_empty_text_needs_ocr", "pdftotext_empty"
        except Exception as exc:  # pragma: no cover - defensive runtime fallback
            last_err = f"pdftotext_error:{exc}"
    else:
        last_err = "pdftotext_not_found"

    # Try optional scientific-python PDF readers if installed in container
    for mod_name in ("pypdf", "PyPDF2", "fitz", "pdfplumber"):
        try:
            mod = __import__(mod_name)
        except Exception:
            continue
        try:
            if mod_name in ("pypdf", "PyPDF2"):
                reader = mod.PdfReader(str(pdf_path))
                pages = [(p.extract_text() or "").strip() for p in reader.pages]
                text = "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)
                if text.strip():
                    return text, "ok", mod_name
                return "", "pdf_empty_text_needs_ocr", f"{mod_name}_empty"
            if mod_name == "fitz":
                doc = mod.open(str(pdf_path))
                pages = [(doc[i].get_text("text") or "").strip() for i in range(len(doc))]
                doc.close()
                text = "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)
                if text.strip():
                    return text, "ok", "pymupdf"
                return "", "pdf_empty_text_needs_ocr", "pymupdf_empty"
            if mod_name == "pdfplumber":
                with mod.open(str(pdf_path)) as pdf:
                    pages = [(p.extract_text() or "").strip() for p in pdf.pages]
                text = "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)
                if text.strip():
                    return text, "ok", "pdfplumber"
                return "", "pdf_empty_text_needs_ocr", "pdfplumber_empty"
        except Exception as exc:  # pragma: no cover
            last_err = f"{mod_name}_error:{exc}"

    return "", "pdf_unavailable", last_err


def format_csv_preview(text: str, delimiter: str) -> str:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = list(reader)
    out_lines: list[str] = []
    for idx, row in enumerate(rows, start=1):
        out_lines.append(f"Row {idx}: " + " | ".join(cell.strip() for cell in row))
    return "\n".join(out_lines)


def classify_file_role(rel_posix: str) -> str:
    low = rel_posix.lower()
    if low == "case.json":
        return "case_spec"
    if low == "task.md":
        return "task_instructions"
    if any(k in low for k in CONTRACT_HINT_KEYWORDS):
        return "prospective_contract"
    return "scientific_source"


def read_input_file(path: pathlib.Path) -> tuple[str, str, str]:
    """Return (text, parse_status, parser_used)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf_text(path)
    if ext in TEXT_EXTS:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return "", "read_error", f"read_error:{exc}"
        if ext in (".html", ".htm"):
            return strip_html(raw), "ok", "html_strip"
        if ext == ".tsv":
            return format_csv_preview(raw, "\t"), "ok", "tsv_reader"
        if ext == ".csv":
            return format_csv_preview(raw, ","), "ok", "csv_reader"
        return raw, "ok", "utf8_text"
    return "", "binary_or_unsupported", f"skipped_ext:{ext or 'none'}"


def extract_contract_hints(case_data: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized contract metadata from case.json without hardcoding schema."""
    output_contract = case_data.get("output_contract")
    if not isinstance(output_contract, dict):
        output_contract = {}

    # Detect explicit constraints, budgets, domains, equipment, or revision triggers in case.json
    detected_sections: dict[str, Any] = {}
    for key in (
        "constraints",
        "budget",
        "budget_cap",
        "resources",
        "equipment",
        "reagents",
        "pricing",
        "booking",
        "bookings",
        "schedule_constraints",
        "parameter_domains",
        "finite_parameter_domains",
        "revision_scenarios",
        "revisions",
        "candidate_plan_requirements",
        "domain",
        "domain_profile",
    ):
        if key in case_data and case_data[key] is not None:
            detected_sections[key] = case_data[key]

    return {
        "case_id": str(case_data.get("case_id") or case_data.get("id") or "unknown_case"),
        "title": str(case_data.get("title") or ""),
        "output_contract": output_contract,
        "output_contract_keys": list(output_contract.keys()),
        "detected_constraint_sections": list(detected_sections.keys()),
    }


def build_index(input_dir: pathlib.Path, work_dir: pathlib.Path, max_lines_per_file: int) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)

    all_files = sorted(
        (p for p in input_dir.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(input_dir).as_posix().lower(),
    )

    case_data: dict[str, Any] = {}
    case_path = input_dir / "case.json"
    case_parse_status = "missing"
    if case_path.exists():
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                case_data = loaded
                case_parse_status = "ok"
            else:
                case_parse_status = "non_object_json"
        except Exception as exc:
            case_parse_status = f"invalid_json:{exc}"

    contract_info = extract_contract_hints(case_data)
    file_records: list[dict[str, Any]] = []
    seen_hashes: dict[str, str] = {}
    duplicates: list[dict[str, str]] = []

    digest_chunks: list[str] = []
    digest_chunks.append("# PLAN CONTEXT DIGEST (AUTO-GENERATED BY context_indexer.py)")
    digest_chunks.append(f"case_id: {contract_info['case_id']}")
    digest_chunks.append(f"title: {contract_info['title']}")
    digest_chunks.append(f"case_json_status: {case_parse_status}")
    digest_chunks.append(
        "output_contract_keys: "
        + (", ".join(contract_info["output_contract_keys"]) if contract_info["output_contract_keys"] else "(none specified)")
    )
    digest_chunks.append(
        "detected_constraint_sections: "
        + (", ".join(contract_info["detected_constraint_sections"]) if contract_info["detected_constraint_sections"] else "(none in case.json root)")
    )
    digest_chunks.append("")

    # Section 1: File Inventory
    inventory_lines: list[str] = ["## 1. FILE INVENTORY"]
    rendered_sections: list[str] = []

    for idx, fpath in enumerate(all_files, start=1):
        rel_posix = fpath.relative_to(input_dir).as_posix()
        role = classify_file_role(rel_posix)
        raw_bytes = fpath.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()[:16]
        dup_of = seen_hashes.get(sha256)
        if dup_of is None:
            seen_hashes[sha256] = rel_posix
        else:
            duplicates.append({"file": rel_posix, "duplicate_of": dup_of, "sha256_prefix": sha256})

        text, status, parser = read_input_file(fpath)
        lines = text.splitlines() if text else []
        line_count = len(lines)

        rec = {
            "source_idx": f"F{idx:02d}",
            "file_path": rel_posix,
            "role": role,
            "size_bytes": len(raw_bytes),
            "sha256_prefix": sha256,
            "duplicate_of": dup_of,
            "parse_status": status,
            "parser": parser,
            "line_count": line_count,
        }
        file_records.append(rec)
        dup_note = f" [DUPLICATE_OF:{dup_of}]" if dup_of else ""
        inventory_lines.append(
            f"- [{rec['source_idx']}] `{rel_posix}` | role={role} | status={status} ({parser}) | lines={line_count} | bytes={len(raw_bytes)}{dup_note}"
        )

        # Avoid duplicating huge task.md if it is the generic Harbor wrapper; still include concise full text if <= max_lines_per_file
        if dup_of:
            rendered_sections.append(
                f"=== FILE [{rec['source_idx']}] {rel_posix} (role={role}) ===\n"
                f"[Identical content to {dup_of}; omitted duplicate dump.]\n"
            )
            continue

        sec_lines = [f"=== FILE [{rec['source_idx']}] {rel_posix} (role={role}, status={status}, lines={line_count}) ==="]
        if status != "ok":
            sec_lines.append(
                f"[PARSE_NOTICE] Could not extract plain text automatically ({status} via {parser}). "
                "Do NOT fabricate content from filename. If PDF is scanned, run pdftoppm + tesseract (see references/error-recovery.md) or record honest uncertainty."
            )
        elif line_count == 0:
            sec_lines.append("[EMPTY_FILE]")
        else:
            if line_count <= max_lines_per_file:
                for lno, ln in enumerate(lines, start=1):
                    sec_lines.append(f"L{lno}: {ln}")
            else:
                head_n = int(max_lines_per_file * 0.7)
                tail_n = max_lines_per_file - head_n
                for lno in range(1, head_n + 1):
                    sec_lines.append(f"L{lno}: {lines[lno - 1]}")
                sec_lines.append(
                    f"... [TRUNCATED {line_count - max_lines_per_file} middle lines (L{head_n + 1}..L{line_count - tail_n}); read original file directly if needed] ..."
                )
                for lno in range(line_count - tail_n + 1, line_count + 1):
                    sec_lines.append(f"L{lno}: {lines[lno - 1]}")
        rendered_sections.append("\n".join(sec_lines) + "\n")

    if duplicates:
        inventory_lines.append("\n### Detected Exact Duplicates")
        for d in duplicates:
            inventory_lines.append(f"- `{d['file']}` == `{d['duplicate_of']}` (sha256:{d['sha256_prefix']})")

    digest_chunks.append("\n".join(inventory_lines))
    digest_chunks.append("")
    digest_chunks.append("## 2. LINE-NUMBERED SOURCE & CONTRACT CONTENTS")
    digest_chunks.append("")
    digest_chunks.extend(rendered_sections)

    digest_path = work_dir / "plan_context_digest.txt"
    digest_path.write_text("\n".join(digest_chunks), encoding="utf-8", newline="\n")

    pdf_issues = [r["file_path"] for r in file_records if r["parse_status"].startswith("pdf_")]
    contract_spec = {
        "case_id": contract_info["case_id"],
        "title": contract_info["title"],
        "case_json_status": case_parse_status,
        "output_contract": contract_info["output_contract"],
        "output_contract_keys": contract_info["output_contract_keys"],
        "detected_constraint_sections": contract_info["detected_constraint_sections"],
        "files": file_records,
        "duplicates": duplicates,
        "pdf_issues": pdf_issues,
        "prospective_contract_files": [
            r["file_path"] for r in file_records if r["role"] == "prospective_contract"
        ],
        "scientific_source_files": [
            r["file_path"] for r in file_records if r["role"] == "scientific_source"
        ],
    }

    spec_path = work_dir / "contract_spec.json"
    spec_path.write_text(json.dumps(contract_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    return {
        "ok": True,
        "case_id": contract_info["case_id"],
        "files_indexed": len(file_records),
        "output_contract_keys": contract_info["output_contract_keys"],
        "pdf_issues": pdf_issues,
        "digest_path": str(digest_path.name),
        "contract_spec_path": str(spec_path.name),
    }


def main(argv: list[str] | None = None) -> int:
    default_in, default_work = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Index experimental planning inputs into a line-numbered digest.")
    parser.add_argument("--input-dir", type=pathlib.Path, default=default_in)
    parser.add_argument("--work-dir", type=pathlib.Path, default=default_work)
    parser.add_argument("--max-lines-per-file", type=int, default=400)
    args = parser.parse_args(argv)

    if not args.input_dir.exists():
        print(json.dumps({"ok": False, "error": f"input_dir not found: {args.input_dir}"}, ensure_ascii=False))
        return 1

    summary = build_index(args.input_dir, args.work_dir, args.max_lines_per_file)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
