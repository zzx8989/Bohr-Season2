#!/usr/bin/env python3
"""Single-pass multi-format corpus indexer, PDF/Office extractor, tiered digest builder, and contract parser (pure stdlib core).

Discovers all files under input_dir, classifies metadata vs bibliographic record
indexes vs primary source documents, preserves natural source IDs (e.g. S01..S09),
extracts line-numbered UTF-8 text snapshots (with exact --- PAGE P --- markers for
PDFs, pure-stdlib XML parsing for DOCX/XLSX/PPTX, RIS/NBIB/BibTeX parsers, and
automatic optional pdftotext/pdfplumber/fitz/pypdf + pdftoppm+tesseract OCR
cascade), builds either a full or tiered work/corpus_digest.txt, separates
ingestion_status (parse_status) from downstream case completion, detects
SHA-256/DOI/title duplicates, parses case.json output_contract requirements, and
logs strictly workspace-relative entries to tool_ledger.jsonl.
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
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".json", ".jsonl", ".yaml", ".yml",
    ".csv", ".tsv", ".bib", ".ris", ".enw", ".nbib", ".tex", ".xml",
    ".html", ".htm", ".rst", ".toml", ".ini", ".cfg", ".py", ".r", ".sql",
}

OFFICE_EXTS = {".docx", ".xlsx", ".pptx"}
DIAGRAM_EXTS = {".svg", ".png", ".pdf"}
SKIP_NAMES = {".DS_Store", "Thumbs.db"}
INDEX_FILE_HINTS = {
    "records.csv", "records.tsv", "records.json", "records.jsonl",
    "index.csv", "bibliography.bib", "references.bib", "manifest.csv",
    "citations.ris", "records.ris", "records.nbib", "records.enw",
}
INDEX_FILE_HINT_RE = re.compile(
    r"(?:records?|catalog|index|bibliograph|references?|citations?|search_results?|corpus_index|manifest|screening_list)",
    re.I,
)
FILE_PATH_ALIASES = (
    "file", "path", "file_path", "rel_path", "source_file",
    "source_path", "pdf_path", "filename", "doc_path", "document",
)

DEFAULT_DIGEST_MAX_CHARS = 160000
MAX_OCR_PAGES = 30
MAX_TABLE_PAGES = 40
MAX_TIERED_TABLE_LINES = 180


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"script", "style"}:
            self._skip = True
        elif t in {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "section", "article"}:
            self._chunks.append("\n")
        elif t in {"td", "th"}:
            self._chunks.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self._chunks.append(data.strip() + " ")

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        lines = [re.sub(r"\s+", " ", ln).strip(" |") for ln in raw.splitlines()]
        cleaned = "\n".join(ln for ln in lines if ln)
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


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


def _alnum_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", text))


def _format_table_markdown(rows: list[list[str]], table_label: str) -> str:
    clean_rows: list[list[str]] = []
    for row in rows:
        cells = [re.sub(r"\s+", " ", str(c or "")).replace("|", "\\|").strip() for c in row]
        if any(cells):
            clean_rows.append(cells)
    if not clean_rows:
        return ""
    width = max(len(r) for r in clean_rows)
    padded = [r + [""] * (width - len(r)) for r in clean_rows]
    lines = [f"[{table_label}]"]
    lines.append("| " + " | ".join(padded[0]) + " |")
    lines.append("|" + "|".join("---" for _ in range(width)) + "|")
    for r in padded[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _count_pdf_pages_fallback(raw_bytes: bytes) -> int | None:
    try:
        matches = re.findall(rb"/Type\s*/Page\b(?!s)", raw_bytes)
        return len(matches) if matches else None
    except Exception:
        return None


def _get_pdfinfo_page_count(pdf_path: pathlib.Path) -> int | None:
    pdfinfo = shutil.which("pdfinfo")
    if not pdfinfo:
        return None
    try:
        proc = subprocess.run([pdfinfo, str(pdf_path)], capture_output=True, timeout=20, check=False)
        if proc.returncode == 0:
            out = proc.stdout.decode("utf-8", errors="replace")
            m = re.search(r"^Pages:\s+(\d+)", out, re.M)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None


def _extract_pdf_tables_by_page(pdf_path: pathlib.Path) -> tuple[dict[int, list[str]], int, int | None]:
    """Optional pdfplumber table extraction (returns page_num -> markdown tables, total_tables, page_count)."""
    try:
        import pdfplumber  # type: ignore
    except ImportError:
        return {}, 0, None

    tables_by_page: dict[int, list[str]] = {}
    total_tables = 0
    page_count: int | None = None
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            page_count = len(pdf.pages)
            for idx, page in enumerate(pdf.pages[:MAX_TABLE_PAGES], start=1):
                extracted = page.extract_tables() or []
                for t_idx, tbl in enumerate(extracted, start=1):
                    if not tbl or len(tbl) < 2:
                        continue
                    md_tbl = _format_table_markdown(tbl, f"TABLE P{idx}.{t_idx}")
                    if md_tbl:
                        tables_by_page.setdefault(idx, []).append(md_tbl)
                        total_tables += 1
    except Exception:
        return {}, 0, page_count
    return tables_by_page, total_tables, page_count


def _try_ocr_pdf(
    pdf_path: pathlib.Path,
    work_dir: pathlib.Path,
    safe_stem: str,
    notes: list[str],
    ocr_events: list[dict[str, Any]],
) -> tuple[str, int | None]:
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not pdftoppm or not tesseract:
        missing = [name for name, path in (("pdftoppm", pdftoppm), ("tesseract", tesseract)) if not path]
        notes.append(f"OCR fallback skipped: missing {', '.join(missing)}")
        return "", None

    ocr_dir = work_dir / "ocr_pages" / safe_stem
    ocr_dir.mkdir(parents=True, exist_ok=True)
    prefix = ocr_dir / "page"
    try:
        render_proc = subprocess.run(
            [pdftoppm, "-png", "-r", "200", "-f", "1", "-l", str(MAX_OCR_PAGES), str(pdf_path), str(prefix)],
            capture_output=True,
            timeout=120,
            check=False,
        )
        if render_proc.returncode != 0:
            err = render_proc.stderr.decode("utf-8", errors="replace").strip()[:200]
            notes.append(f"pdftoppm failed (code {render_proc.returncode}): {err}")
            ocr_events.append({"file": pdf_path.name, "tool": "pdftoppm", "status": "failed", "detail": err})
            return "", None
    except Exception as exc:
        notes.append(f"pdftoppm exception: {exc}")
        ocr_events.append({"file": pdf_path.name, "tool": "pdftoppm", "status": "failed", "detail": str(exc)})
        return "", None

    page_imgs = sorted(ocr_dir.glob("page-*.png"))
    if not page_imgs:
        notes.append("pdftoppm produced no page images")
        return "", None

    ocr_pages: list[str] = []
    for idx, img_path in enumerate(page_imgs, start=1):
        text_out = ""
        for lang_args in (["-l", "eng+chi_sim"], ["-l", "eng"], []):
            try:
                t_proc = subprocess.run(
                    [tesseract, str(img_path), "stdout", *lang_args],
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
                if t_proc.returncode == 0:
                    text_out = t_proc.stdout.decode("utf-8", errors="replace").strip()
                    if text_out:
                        break
            except Exception:
                continue
        ocr_pages.append(f"--- PAGE {idx} (OCR) ---\n{text_out}")

    combined = "\n\n".join(ocr_pages).strip()
    ocr_events.append({
        "file": pdf_path.name,
        "tool": "pdftoppm+tesseract",
        "pages_ocrd": len(page_imgs),
        "status": "completed" if _alnum_count(combined) >= 20 else "empty",
    })
    return combined, len(page_imgs)


def extract_pdf_text(
    pdf_path: pathlib.Path,
    raw_bytes: bytes,
    work_dir: pathlib.Path,
    safe_stem: str,
    ocr_events: list[dict[str, Any]],
) -> tuple[str, str, list[str], int | None, int]:
    """Extract PDF text with exact --- PAGE P --- markers, optional tables, and OCR fallback.

    Returns: (text, method, notes, page_count, table_count).
    """
    notes: list[str] = []
    page_count = _get_pdfinfo_page_count(pdf_path)

    # Probe optional pdfplumber tables once only if a text extractor succeeds or pdfplumber is primary
    def _assemble_pages(page_texts: list[str], tables_by_page: dict[int, list[str]]) -> str:
        blocks: list[str] = []
        for idx, pt in enumerate(page_texts, start=1):
            chunk = f"--- PAGE {idx} ---\n{pt.strip()}"
            if idx in tables_by_page:
                chunk += "\n\n" + "\n\n".join(tables_by_page[idx])
            blocks.append(chunk)
        return "\n\n".join(blocks).strip()

    # 1. pymupdf -> fitz (block-ordered reading order keeps 2-column academic PDFs contiguous)
    #    followed by pdfplumber -> pypdf -> PyPDF2, with pdftotext (no -layout) as clean fallback.
    for mod_name in ("pymupdf", "fitz", "pdfplumber", "pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
        except ImportError:
            continue
        try:
            page_texts: list[str] = []
            tables_by_page: dict[int, list[str]] = {}
            table_count = 0
            if mod_name in {"pymupdf", "fitz"}:
                doc = mod.open(str(pdf_path))
                page_count = len(doc)
                for p_idx, page in enumerate(doc, start=1):
                    # sort=False follows PDF content-stream / natural column block order
                    page_texts.append(page.get_text("text", sort=False) or "")
                doc.close()
                if _alnum_count("\n".join(page_texts)) >= 30:
                    tables_by_page, table_count, _ = _extract_pdf_tables_by_page(pdf_path)
                    method = f"{mod_name}+pdfplumber_tables" if table_count > 0 else mod_name
                    return _assemble_pages(page_texts, tables_by_page), method, notes, page_count, table_count
                notes.append(f"{mod_name} extracted near-empty text (possibly scanned PDF)")
            elif mod_name == "pdfplumber":
                with mod.open(str(pdf_path)) as pdf:
                    page_count = len(pdf.pages)
                    for p_idx, page in enumerate(pdf.pages, start=1):
                        page_texts.append(page.extract_text() or "")
                        if p_idx <= MAX_TABLE_PAGES:
                            for t_idx, tbl in enumerate(page.extract_tables() or [], start=1):
                                if tbl and len(tbl) >= 2:
                                    md_tbl = _format_table_markdown(tbl, f"TABLE P{p_idx}.{t_idx}")
                                    if md_tbl:
                                        tables_by_page.setdefault(p_idx, []).append(md_tbl)
                                        table_count += 1
                if _alnum_count("\n".join(page_texts)) >= 30 or table_count > 0:
                    return _assemble_pages(page_texts, tables_by_page), "pdfplumber", notes, page_count, table_count
                notes.append("pdfplumber extracted near-empty text (possibly scanned PDF)")
            else:
                reader = mod.PdfReader(str(pdf_path))
                page_count = len(reader.pages)
                for p in reader.pages:
                    page_texts.append(p.extract_text() or "")
                if _alnum_count("\n".join(page_texts)) >= 30:
                    return _assemble_pages(page_texts, {}), mod_name, notes, page_count, 0
                notes.append(f"{mod_name} extracted near-empty text (possibly scanned PDF)")
        except Exception as exc:
            notes.append(f"{mod_name} exception: {exc}")

    # 2. pdftotext WITHOUT -layout (avoids splicing left & right columns on the same line)
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, str(pdf_path), "-"],
                capture_output=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0:
                raw_out = proc.stdout.decode("utf-8", errors="replace")
                raw_pages = raw_out.split("\x0c")
                if len(raw_pages) > 1 and not raw_pages[-1].strip():
                    raw_pages = raw_pages[:-1]
                if _alnum_count(raw_out) >= 30:
                    tables_by_page, table_count, plumber_pages = _extract_pdf_tables_by_page(pdf_path)
                    final_pages = page_count or plumber_pages or len(raw_pages)
                    method = "pdftotext+pdfplumber_tables" if table_count > 0 else "pdftotext"
                    return _assemble_pages(raw_pages, tables_by_page), method, notes, final_pages, table_count
                notes.append("pdftotext returned near-empty text (possibly scanned PDF)")
                if page_count is None and raw_pages:
                    page_count = len(raw_pages)
            else:
                notes.append(f"pdftotext failed with code {proc.returncode}")
        except Exception as exc:
            notes.append(f"pdftotext exception: {exc}")

    # 3. Automatic OCR fallback (pdftoppm + tesseract) for scanned PDFs
    ocr_text, ocr_pages = _try_ocr_pdf(pdf_path, work_dir, safe_stem, notes, ocr_events)
    if _alnum_count(ocr_text) >= 20:
        return ocr_text, "ocr_tesseract", notes, page_count or ocr_pages, 0

    if page_count is None:
        page_count = _count_pdf_pages_fallback(raw_bytes)
    notes.append("No PDF text extractor or OCR succeeded; do not fabricate PDF contents.")
    return "", "pdf_unavailable", notes, page_count, 0


def extract_docx_text(path: pathlib.Path) -> tuple[str, str, list[str], int]:
    """Pure-stdlib DOCX text and table extractor via zipfile + ElementTree."""
    notes: list[str] = []
    table_count = 0
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return "", "docx_invalid", ["Missing word/document.xml"], 0
            root = ET.fromstring(zf.read("word/document.xml"))
    except Exception as exc:
        return "", "docx_error", [f"DOCX read error: {exc}"], 0

    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1] if "}" in tag else tag

    def _para_text(elem: ET.Element) -> str:
        parts = [node.text for node in elem.iter() if _local(node.tag) == "t" and node.text]
        return "".join(parts).strip()

    body = next((el for el in root.iter() if _local(el.tag) == "body"), root)
    blocks: list[str] = []
    for child in list(body):
        tag = _local(child.tag)
        if tag == "p":
            txt = _para_text(child)
            if txt:
                blocks.append(txt)
        elif tag == "tbl":
            rows: list[list[str]] = []
            for tr in child:
                if _local(tr.tag) != "tr":
                    continue
                row_cells: list[str] = []
                for tc in tr:
                    if _local(tc.tag) != "tc":
                        continue
                    cell_paras = [_para_text(p) for p in tc if _local(p.tag) == "p"]
                    row_cells.append(" ".join(p for p in cell_paras if p))
                if any(row_cells):
                    rows.append(row_cells)
            if rows:
                table_count += 1
                md_tbl = _format_table_markdown(rows, f"DOCX TABLE {table_count}")
                if md_tbl:
                    blocks.append(md_tbl)

    return "\n\n".join(blocks).strip(), "docx_xml", notes, table_count


def _col_ref_to_idx(cell_ref: str) -> int:
    m = re.match(r"^([A-Za-z]+)", cell_ref or "")
    if not m:
        return 0
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def extract_xlsx_text(path: pathlib.Path) -> tuple[str, str, list[str], int, list[dict[str, Any]]]:
    """Pure-stdlib XLSX worksheet extractor via zipfile + ElementTree."""
    notes: list[str] = []
    records: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in sroot:
                    if si.tag.rsplit("}", 1)[-1] == "si":
                        shared.append("".join(n.text or "" for n in si.iter() if n.tag.rsplit("}", 1)[-1] == "t"))

            # Resolve sheet display names and paths
            sheet_entries: list[tuple[str, str]] = []
            if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                rel_map: dict[str, str] = {}
                for rel in rel_root:
                    rid = rel.attrib.get("Id")
                    target = rel.attrib.get("Target", "")
                    if rid and target:
                        target_clean = target.lstrip("/")
                        if not target_clean.startswith("xl/"):
                            target_clean = "xl/" + target_clean
                        rel_map[rid] = target_clean
                for sh in wb_root.iter():
                    if sh.tag.rsplit("}", 1)[-1] == "sheet":
                        sname = sh.attrib.get("name", "Sheet")
                        rid = next((v for k, v in sh.attrib.items() if k.endswith("}id") or k == "r:id"), None)
                        if rid and rid in rel_map and rel_map[rid] in names:
                            sheet_entries.append((sname, rel_map[rid]))
            if not sheet_entries:
                sheet_paths = sorted(n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
                sheet_entries = [(pathlib.Path(sp).stem, sp) for sp in sheet_paths]

            blocks: list[str] = []
            table_count = 0
            for sname, spath in sheet_entries:
                sroot = ET.fromstring(zf.read(spath))
                rows: list[list[str]] = []
                for row_el in sroot.iter():
                    if row_el.tag.rsplit("}", 1)[-1] != "row":
                        continue
                    row_map: dict[int, str] = {}
                    max_c = -1
                    for c_el in row_el:
                        if c_el.tag.rsplit("}", 1)[-1] != "c":
                            continue
                        col_i = _col_ref_to_idx(c_el.attrib.get("r", "")) if c_el.attrib.get("r") else (max_c + 1)
                        ctype = c_el.attrib.get("t", "")
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(n.text or "" for n in c_el.iter() if n.tag.rsplit("}", 1)[-1] == "t")
                        else:
                            v_el = next((ch for ch in c_el if ch.tag.rsplit("}", 1)[-1] == "v"), None)
                            raw_v = (v_el.text or "") if v_el is not None else ""
                            if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                                val = shared[int(raw_v)]
                            elif ctype == "b":
                                val = "TRUE" if raw_v == "1" else "FALSE"
                            else:
                                val = raw_v
                        row_map[col_i] = val.strip()
                        max_c = max(max_c, col_i)
                    if max_c >= 0:
                        row_vals = [row_map.get(i, "") for i in range(max_c + 1)]
                        if any(row_vals):
                            rows.append(row_vals)
                if rows:
                    table_count += 1
                    md_tbl = _format_table_markdown(rows[:300], f"SHEET: {sname}")
                    if md_tbl:
                        blocks.append(md_tbl)
                    # Check if sheet looks like a bibliographic record table
                    headers = [h.strip().lower() for h in rows[0]]
                    if any(h in {"record_id", "source_id", "title", "doi", "pmid"} for h in headers):
                        for r_idx, r_vals in enumerate(rows[1:501], start=1):
                            rmap = {headers[i]: (r_vals[i] if i < len(r_vals) else "") for i in range(len(headers)) if headers[i]}
                            title = rmap.get("title") or rmap.get("paper") or rmap.get("name") or ""
                            fval = next((rmap.get(a, "") for a in FILE_PATH_ALIASES if rmap.get(a)), "")
                            if title or rmap.get("doi") or rmap.get("pmid") or rmap.get("source_id") or rmap.get("record_id"):
                                records.append({
                                    "record_index": r_idx,
                                    "record_id": rmap.get("record_id") or rmap.get("id") or f"ROW-{r_idx:02d}",
                                    "source_id": rmap.get("source_id", ""),
                                    "title": title[:200],
                                    "doi": rmap.get("doi", ""),
                                    "year": rmap.get("year", ""),
                                    "file": fval,
                                })
            return "\n\n".join(blocks).strip(), "xlsx_xml", notes, table_count, records
    except Exception as exc:
        return "", "xlsx_error", [f"XLSX read error: {exc}"], 0, []


def extract_pptx_text(path: pathlib.Path) -> tuple[str, str, list[str], int]:
    """Pure-stdlib PPTX slide text extractor via zipfile + ElementTree."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            slide_paths = [n for n in zf.namelist() if re.match(r"^ppt/slides/slide(\d+)\.xml$", n)]
            slide_paths.sort(key=lambda n: int(re.search(r"slide(\d+)\.xml$", n).group(1)))  # type: ignore[union-attr]
            blocks: list[str] = []
            for idx, sp in enumerate(slide_paths, start=1):
                root = ET.fromstring(zf.read(sp))
                texts = [n.text.strip() for n in root.iter() if n.tag.rsplit("}", 1)[-1] == "t" and n.text and n.text.strip()]
                blocks.append(f"--- SLIDE {idx} ---\n" + "\n".join(texts))
            return "\n\n".join(blocks).strip(), "pptx_xml", [], len(slide_paths)
    except Exception as exc:
        return "", "pptx_error", [f"PPTX read error: {exc}"], 0


def extract_headings(text: str, ext: str) -> list[str]:
    headings: list[str] = []
    for i, line in enumerate(text.splitlines(), start=1):
        s = line.strip()
        if not s:
            continue
        if ext in {".md", ".markdown"} and re.match(r"^#{1,4}\s+\S", s):
            headings.append(f"L{i}: {s[:120]}")
        elif re.match(r"^---\s*(?:PAGE|SLIDE)\s+\d+.*---$", s):
            headings.append(f"L{i}: {s}")
        elif re.match(r"^\[(?:TABLE|DOCX TABLE|SHEET:)", s):
            headings.append(f"L{i}: {s[:120]}")
        elif re.match(r"^(?:\d+(?:\.\d+)*|[IVX]+)\.\s+[A-Z\u4e00-\u9fff]", s) and len(s) <= 100:
            headings.append(f"L{i}: {s}")
        if len(headings) >= 50:
            break
    return headings


def extract_dois_and_years(text: str) -> tuple[list[str], list[int]]:
    dois = sorted(set(re.findall(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b", text)))[:20]
    years = sorted({int(y) for y in re.findall(r"\b(19[89]\d|20[0-3]\d)\b", text)})
    return dois, years


def _extract_ris_records(raw_text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    cur: dict[str, str] = {}
    idx = 0
    for line in raw_text.splitlines():
        m = re.match(r"^([A-Z0-9]{2})\s{1,2}-\s?(.*)$", line.strip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {}
        elif tag in {"TI", "T1"} and not cur.get("title"):
            cur["title"] = val
        elif tag == "DO" and not cur.get("doi"):
            cur["doi"] = val
        elif tag in {"PY", "Y1"} and not cur.get("year"):
            ym = re.search(r"\b(\d{4})\b", val)
            cur["year"] = ym.group(1) if ym else val[:4]
        elif tag == "ID" and not cur.get("record_id"):
            cur["record_id"] = val
        elif tag == "ER":
            if cur:
                idx += 1
                records.append({
                    "record_index": idx,
                    "record_id": cur.get("record_id") or f"RIS-{idx:02d}",
                    "source_id": "",
                    "title": cur.get("title", "")[:200],
                    "doi": cur.get("doi", ""),
                    "year": cur.get("year", ""),
                    "file": "",
                })
                cur = {}
    return records


def _extract_nbib_records(raw_text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    chunks = re.split(r"\n\s*\n", raw_text.strip())
    for idx, ch in enumerate(chunks, start=1):
        pmid_m = re.search(r"^PMID-\s*(\S+)", ch, re.M)
        ti_m = re.search(r"^TI\s*-\s*(.+?)(?=\n[A-Z]{2,4}\s*-|\Z)", ch, re.M | re.S)
        dp_m = re.search(r"^DP\s*-\s*(\d{4})", ch, re.M)
        doi_m = re.search(r"^(?:LID|AID)\s*-\s*(10\.\S+?)\s+\[doi\]", ch, re.M)
        if pmid_m or ti_m:
            records.append({
                "record_index": idx,
                "record_id": f"PMID-{pmid_m.group(1)}" if pmid_m else f"NBIB-{idx:02d}",
                "source_id": "",
                "title": re.sub(r"\s+", " ", ti_m.group(1)).strip()[:200] if ti_m else "",
                "doi": doi_m.group(1).strip() if doi_m else "",
                "year": dp_m.group(1) if dp_m else "",
                "file": "",
            })
    return records


def _extract_enw_records(raw_text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    chunks = re.split(r"\n\s*\n", raw_text.strip())
    for idx, ch in enumerate(chunks, start=1):
        ti_m = re.search(r"^%T\s+(.+)$", ch, re.M)
        yr_m = re.search(r"^%D\s+(\d{4})", ch, re.M)
        doi_m = re.search(r"^%R\s+(\S+)", ch, re.M)
        if ti_m or doi_m:
            records.append({
                "record_index": idx,
                "record_id": f"ENW-{idx:02d}",
                "source_id": "",
                "title": ti_m.group(1).strip()[:200] if ti_m else "",
                "doi": doi_m.group(1).strip() if doi_m else "",
                "year": yr_m.group(1) if yr_m else "",
                "file": "",
            })
    return records


def _pick_file_alias(mapping: dict[str, Any]) -> str:
    lower_lookup = {str(k).strip().lower(): v for k, v in mapping.items()}
    for alias in FILE_PATH_ALIASES:
        val = lower_lookup.get(alias)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _has_bib_fields(records: list[dict[str, Any]]) -> bool:
    if not records:
        return False
    hits = 0
    for r in records[:10]:
        has_title = bool((r.get("title") or "").strip())
        has_id = bool((r.get("doi") or "").strip()) or bool(re.match(r"^(?:R|REC|PMID|RIS|BIB|NBIB|ENW)[-_]?\d+", str(r.get("record_id") or ""), re.I))
        if has_title and has_id:
            hits += 1
    return hits >= 1


def extract_structured_records(path: pathlib.Path, raw_text: str) -> list[dict[str, Any]]:
    """Extract bibliographic/tabular record summaries from JSON/JSONL/CSV/TSV/BibTeX/RIS/NBIB/ENW files."""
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
            for key in ("records", "sources", "papers", "documents", "studies", "items", "literature", "catalog"):
                if isinstance(obj.get(key), list):
                    candidates = obj[key]
                    break
        for idx, rec in enumerate(candidates, start=1):
            if isinstance(rec, dict):
                records.append({
                    "record_index": idx,
                    "record_id": str(rec.get("id") or rec.get("record_id") or rec.get("pmid") or f"R{idx:02d}"),
                    "source_id": str(rec.get("source_id") or ""),
                    "title": str(rec.get("title") or rec.get("name") or "")[:200],
                    "doi": str(rec.get("doi") or ""),
                    "year": rec.get("year"),
                    "file": _pick_file_alias(rec),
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
                    "record_id": str(rec.get("id") or rec.get("record_id") or rec.get("pmid") or f"R{idx:02d}"),
                    "source_id": str(rec.get("source_id") or ""),
                    "title": str(rec.get("title") or rec.get("name") or "")[:200],
                    "doi": str(rec.get("doi") or ""),
                    "year": rec.get("year"),
                    "file": _pick_file_alias(rec),
                })
    elif ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        try:
            reader = csv.DictReader(io.StringIO(raw_text), delimiter=delim)
            for idx, row in enumerate(reader, start=1):
                if idx > 500:
                    break
                lower_map = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
                rid = lower_map.get("record_id") or lower_map.get("id") or lower_map.get("pmid") or f"ROW-{idx:02d}"
                title = lower_map.get("title") or lower_map.get("paper") or lower_map.get("name") or ""
                if title or lower_map.get("doi") or lower_map.get("pmid") or lower_map.get("source_id") or lower_map.get("record_id"):
                    records.append({
                        "record_index": idx,
                        "record_id": rid,
                        "source_id": lower_map.get("source_id", ""),
                        "title": title[:200],
                        "doi": lower_map.get("doi", ""),
                        "year": lower_map.get("year", ""),
                        "file": _pick_file_alias(lower_map),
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
    elif ext == ".ris":
        return _extract_ris_records(raw_text)
    elif ext == ".nbib":
        return _extract_nbib_records(raw_text)
    elif ext == ".enw":
        return _extract_enw_records(raw_text)
    return records


def _detect_primary_language(text: str) -> str:
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", text or ""))
    latin_count = len(re.findall(r"[A-Za-z]", text or ""))
    total = cjk_count + latin_count
    if total == 0:
        return "en"
    return "zh" if (cjk_count / total) >= 0.25 else "en"


def _extract_tiered_table_blocks(numbered_text: str, max_lines: int = MAX_TIERED_TABLE_LINES) -> list[str]:
    """Preserve complete [TABLE ...], [DOCX TABLE ...], and [SHEET: ...] blocks inside tiered digests."""
    lines = numbered_text.splitlines()
    captured: list[str] = []
    in_table = False
    for ln in lines:
        body = re.sub(r"^L\d+:\s?", "", ln).strip()
        if re.match(r"^\[(?:TABLE|DOCX TABLE|SHEET:)", body):
            in_table = True
            captured.append(ln)
        elif in_table:
            if body.startswith("|") or (not body and captured and captured[-1].strip()):
                if not body:
                    in_table = False
                    captured.append("")
                else:
                    captured.append(ln)
            else:
                in_table = False
        if len(captured) >= max_lines:
            captured.append(f"... [table preview capped at {max_lines} lines; use corpus_query.py for more] ...")
            break
    while captured and not captured[-1].strip():
        captured.pop()
    return captured


def extract_contract_spec(input_dir: pathlib.Path) -> dict[str, Any]:
    """Parse case.json and task.md to summarize case_id, language, output_contract, and expected output files."""
    case_path = input_dir / "case.json"
    task_path = input_dir / "task.md"
    task_text = ""
    if task_path.exists():
        try:
            task_text = task_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            task_text = ""

    # Gather existing input filenames so input files are never confused with expected output deliverables
    existing_input_rels: set[str] = set()
    existing_input_names: set[str] = set()
    if input_dir.exists():
        for p in input_dir.rglob("*"):
            if p.is_file():
                rel = str(p.relative_to(input_dir)).replace("\\", "/")
                existing_input_rels.add(rel.lower())
                existing_input_names.add(p.name.lower())

    spec: dict[str, Any] = {
        "case_json_present": case_path.exists(),
        "case_id": None,
        "title": None,
        "research_question": None,
        "primary_language": _detect_primary_language(task_text),
        "output_contract_keys": [],
        "output_contract_raw": None,
        "expected_output_files": [],
        "has_diagram_requirement": False,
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
    lang_probe = f"{spec['title'] or ''}\n{spec['research_question'] or ''}\n{task_text[:2000]}"
    spec["primary_language"] = _detect_primary_language(lang_probe)

    oc = data.get("output_contract")
    spec["output_contract_raw"] = oc
    found_files: list[str] = []
    file_re = re.compile(r"([A-Za-z0-9_./-]+\.(?:json|md|csv|tsv|txt|html|svg|png|pdf|bibtex|bib))")

    def _add_candidate(cand: str) -> None:
        cleaned = cand.strip().lstrip("./").replace("\\", "/")
        if cleaned.startswith("output/"):
            cleaned = cleaned[len("output/"):]
        if cleaned.startswith("input/") or cleaned.startswith("sources/") or cleaned.startswith("papers/"):
            return
        low = cleaned.lower()
        base = pathlib.Path(cleaned).name.lower()
        if low in existing_input_rels or base in existing_input_names:
            return
        if base in {"case.json", "task.md", "skill.md", "corpus_manifest.json", "contract_spec.json"}:
            return
        if cleaned not in found_files:
            found_files.append(cleaned)

    if isinstance(oc, dict):
        spec["output_contract_keys"] = list(oc.keys())
        for m in file_re.finditer(json.dumps(oc, ensure_ascii=False)):
            _add_candidate(m.group(1))
    for extra_key in ("expected_files", "required_files", "deliverables"):
        val = data.get(extra_key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and "." in item:
                    _add_candidate(item)
    # Also scan task.md output/deliverable mentions conservatively (backticked or under /app/output/)
    if task_text:
        for m in re.finditer(r"(?:/app/output/|output/|`|\b)([A-Za-z0-9_-]+\.(?:json|md|csv|tsv|svg|png|pdf))(?:`|\b)", task_text):
            raw_m = m.group(1)
            # Only add task.md matches if explicitly prefixed with output/ or known deliverable pattern
            if "output/" in m.group(0) or re.match(r"^(?:result|report|synthesis|evidence|screening|search_plan|prisma|sub_question)", raw_m, re.I):
                _add_candidate(raw_m)

    spec["expected_output_files"] = found_files
    spec["has_diagram_requirement"] = any(pathlib.Path(f).suffix.lower() in DIAGRAM_EXTS for f in found_files)

    for key in ("constraints", "scope", "screening_rules", "search_protocol", "budget", "time_window", "rubric"):
        if key in data:
            spec["constraints"][key] = data[key]

    return spec


def _detect_natural_source_id(rel_path: str, text: str) -> str | None:
    stem = pathlib.Path(rel_path).stem
    m = re.match(r"^(S\d{1,3}|P\d{1,3})(?:[_\-.]|$)", stem, re.I)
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


def index_corpus(
    input_dir: pathlib.Path,
    work_dir: pathlib.Path,
    digest_max_chars: int = DEFAULT_DIGEST_MAX_CHARS,
) -> dict[str, Any]:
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
    all_base_set = {p.name for p in all_paths}
    base_to_rel: dict[str, str] = {}
    for rel_p in sorted(all_rel_set):
        base_to_rel.setdefault(pathlib.Path(rel_p).name, rel_p)

    decoded_items: list[dict[str, Any]] = []
    hash_seen: dict[str, str] = {}
    duplicates: list[dict[str, Any]] = []
    extraction_warnings: list[str] = []
    ocr_events: list[dict[str, Any]] = []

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
        page_count: int | None = None
        table_count = 0
        extra_records: list[dict[str, Any]] = []

        if ext == ".pdf":
            safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", rel)
            text, method, notes, page_count, table_count = extract_pdf_text(fpath, raw_bytes, work_dir, safe_stem, ocr_events)
            if not text:
                extraction_warnings.append(f"{rel}: PDF text extraction empty ({'; '.join(notes)})")
        elif ext == ".docx":
            text, method, notes, table_count = extract_docx_text(fpath)
            if not text:
                extraction_warnings.append(f"{rel}: DOCX extraction empty ({'; '.join(notes)})")
        elif ext == ".xlsx":
            text, method, notes, table_count, extra_records = extract_xlsx_text(fpath)
            if not text:
                extraction_warnings.append(f"{rel}: XLSX extraction empty ({'; '.join(notes)})")
        elif ext == ".pptx":
            text, method, notes, page_count = extract_pptx_text(fpath)
            if not text:
                extraction_warnings.append(f"{rel}: PPTX extraction empty ({'; '.join(notes)})")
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
                    extraction_warnings.append(f"{rel}: Unsupported binary format skipped")
            except UnicodeDecodeError:
                method = "binary_skipped"
                notes.append("Binary file; not decoded as text")
                extraction_warnings.append(f"{rel}: Unsupported binary format skipped")

        records = extra_records if extra_records else (extract_structured_records(fpath, text) if (text and not is_meta) else [])
        ref_hits = 0
        for r in records:
            rf = (r.get("file") or "").replace("\\", "/").lstrip("./").strip()
            if not rf:
                continue
            if rf in all_rel_set or pathlib.Path(rf).name in all_base_set:
                ref_hits += 1
        non_meta_total = sum(1 for r in all_rel_set if r not in {"case.json", "task.md"})
        fname_low = fpath.name.lower()
        name_is_index_hint = (fname_low in INDEX_FILE_HINTS) or (
            ext in {".csv", ".tsv", ".json", ".jsonl", ".ris", ".nbib", ".enw", ".bib"}
            and bool(INDEX_FILE_HINT_RE.search(fpath.stem))
            and not re.match(r"^(?:S\d{1,3}|P\d{1,3})(?:[_\-.]|$)", fpath.stem, re.I)
        )
        is_record_index = (
            not is_meta
            and non_meta_total > 1
            and (
                ref_hits >= 2
                or (name_is_index_hint and len(records) >= 1 and (fname_low in INDEX_FILE_HINTS or _has_bib_fields(records)))
                or (ext in {".ris", ".nbib", ".enw", ".bib"} and len(records) >= 2 and non_meta_total >= 3)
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
            "page_count": page_count,
            "table_count": table_count,
            "records": records,
        })

    # Map file -> source_id from record index tables first (supporting both exact rel_path and basename)
    index_file_to_sid: dict[str, str] = {}
    for item in decoded_items:
        if item["is_record_index"]:
            for r in item["records"]:
                rf = (r.get("file") or "").replace("\\", "/").lstrip("./").strip()
                rsid = (r.get("source_id") or "").strip()
                if rf and rsid:
                    if rf not in index_file_to_sid:
                        index_file_to_sid[rf] = rsid
                    bn = pathlib.Path(rf).name
                    resolved_rel = base_to_rel.get(bn)
                    if resolved_rel and resolved_rel not in index_file_to_sid:
                        index_file_to_sid[resolved_rel] = rsid

    # Pass 2: Assign stable IDs, write snapshots, compute total size for full vs tiered digest
    used_sids: set[str] = set()
    files_index: list[dict[str, Any]] = []
    all_records: list[dict[str, Any]] = []
    snapshot_cache: list[tuple[dict[str, Any], str]] = []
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
        ingestion_ok = bool(text.strip()) if not is_meta else True

        if text:
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", rel) + ".numbered.txt"
            snap_path = extracted_dir / safe_name
            line_count, numbered = write_numbered_snapshot(text, snap_path)
            snapshot_rel = f"extracted_text/{safe_name}"
            headings = extract_headings(text, ext)
            dois, years = extract_dois_and_years(text)

            if is_idx:
                for r in item["records"]:
                    r_copy = dict(r)
                    r_copy["index_file"] = rel
                    if not r_copy.get("source_id"):
                        r_copy["source_id"] = sid
                    all_records.append(r_copy)

        entry = {
            "source_id": sid,
            "role": role,
            "rel_path": rel,
            "is_metadata_file": is_meta,
            "is_record_index": is_idx,
            "extension": ext,
            "size_bytes": item["size_bytes"],
            "sha256_16": item["sha256_16"],
            "extraction_method": item["method"],
            "ingestion_ok": ingestion_ok,
            "page_count": item["page_count"],
            "table_count": item["table_count"],
            "line_count": line_count,
            "char_count": len(text),
            "snapshot_rel_path": snapshot_rel,
            "headings": headings,
            "dois": dois,
            "years_mentioned": years,
            "structured_record_count": len(item["records"]),
            "notes": item["notes"],
        }
        files_index.append(entry)
        if not is_meta:
            snapshot_cache.append((entry, numbered))

    # Duplicate detection by DOI or normalized title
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

    primary_sources = [f for f in files_index if f["role"] == "source_document"]
    record_index_files = [f for f in files_index if f["role"] == "record_index"]
    meta_files = [f for f in files_index if f["role"] == "metadata"]

    ok_primary = sum(1 for f in primary_sources if f["ingestion_ok"])
    failed_primary = [f["rel_path"] for f in primary_sources if not f["ingestion_ok"]]
    if not primary_sources:
        ingestion_status = "ok"
    elif ok_primary == len(primary_sources):
        ingestion_status = "ok"
    elif ok_primary > 0:
        ingestion_status = "partial"
    else:
        ingestion_status = "failed"

    total_non_meta_chars = sum(len(num) for _, num in snapshot_cache)
    digest_mode = "full" if total_non_meta_chars <= digest_max_chars else "tiered"

    digest_sections: list[str] = [
        f"# Corpus Digest — {contract_spec.get('case_id') or 'unspecified'}",
        f"- **Digest Mode**: `{digest_mode}` (total non-meta chars={total_non_meta_chars}, threshold={digest_max_chars})",
        f"- **Ingestion Status (`parse_status`)**: `{ingestion_status}` (primary sources ok={ok_primary}/{len(primary_sources)})",
        f"- **Primary Language**: `{contract_spec.get('primary_language', 'en')}`",
        f"- **Output Contract Keys**: {json.dumps(contract_spec.get('output_contract_keys', []), ensure_ascii=False)}",
    ]
    if contract_spec.get("expected_output_files"):
        digest_sections.append(f"- **Expected Output Files**: {json.dumps(contract_spec['expected_output_files'], ensure_ascii=False)}")
    if contract_spec.get("research_question"):
        digest_sections.append(f"- **Research Question**: {contract_spec['research_question']}")
    if contract_spec.get("constraints"):
        digest_sections.append(f"- **Input Constraints / Rules**: {json.dumps(contract_spec['constraints'], ensure_ascii=False)}")
    if duplicates:
        digest_sections.append(f"- **Detected Duplicates**: {json.dumps(duplicates, ensure_ascii=False)}")
    if failed_primary:
        digest_sections.append(f"- **Unreadable / Failed Primary Sources**: {json.dumps(failed_primary, ensure_ascii=False)}")
    if digest_mode == "tiered":
        digest_sections.append(
            "- **Large Corpus Notice**: Full text exceeds single-read threshold. "
            "Use `python <SKILL_DIR>/scripts/corpus_query.py --work-dir <WORK_DIR> --sq SQ1 --query \"...\"` "
            "(or `--plan <WORK_DIR>/research_plan.json`) to retrieve deduplicated exact page/line windows per sub-question."
        )
    digest_sections.append("")

    for entry, numbered in snapshot_cache:
        sid = entry["source_id"]
        rel = entry["rel_path"]
        role = entry["role"]
        p_info = f", pages={entry['page_count']}" if entry["page_count"] else ""
        t_info = f", tables={entry['table_count']}" if entry["table_count"] else ""
        digest_sections.append(
            f"=== [{sid}] {rel} (role={role}, method={entry['extraction_method']}, lines={entry['line_count']}{p_info}{t_info}) ==="
        )
        if not entry["ingestion_ok"]:
            digest_sections.append(f"[UNREADABLE SOURCE — DO NOT FABRICATE] Notes: {'; '.join(entry['notes'])}")
            digest_sections.append("")
            continue
        if digest_mode == "full":
            digest_sections.append(numbered)
        else:
            if role == "record_index":
                n_lines = numbered.splitlines()
                digest_sections.append("\n".join(n_lines[:200]))
                if len(n_lines) > 200:
                    digest_sections.append(f"... [{len(n_lines) - 200} more record lines in work/{entry['snapshot_rel_path']}] ...")
            else:
                if entry["dois"]:
                    digest_sections.append(f"DOIs: {', '.join(entry['dois'][:5])}")
                if entry["years_mentioned"]:
                    digest_sections.append(f"Years: {entry['years_mentioned'][:10]}")
                if entry["headings"]:
                    digest_sections.append("Outline: " + " | ".join(entry["headings"][:25]))
                n_lines = numbered.splitlines()
                head_end = min(len(n_lines), 40)
                # Never slice mid-table at head preview boundary
                while head_end < len(n_lines):
                    prev_body = re.sub(r"^L\d+:\s?", "", n_lines[head_end - 1]).strip()
                    cur_body = re.sub(r"^L\d+:\s?", "", n_lines[head_end]).strip()
                    if (prev_body.startswith("|") or re.match(r"^\[(?:TABLE|DOCX TABLE|SHEET:)", prev_body)) and cur_body.startswith("|"):
                        head_end += 1
                    else:
                        break
                digest_sections.append("\n".join(n_lines[:head_end]))
                table_blocks = _extract_tiered_table_blocks("\n".join(n_lines[head_end:]))
                if table_blocks:
                    digest_sections.append("[TIERED PRESERVED TABLES]")
                    digest_sections.extend(table_blocks)
                if len(n_lines) > head_end:
                    digest_sections.append(
                        f"... [TIERED PREVIEW: full {len(n_lines)} lines in work/{entry['snapshot_rel_path']}; "
                        f"query with corpus_query.py] ..."
                    )
                if len(n_lines) > head_end + 25:
                    digest_sections.append("[TAIL / CONCLUSION PREVIEW]")
                    digest_sections.extend(n_lines[-25:])
        digest_sections.append("")

    digest_path = work_dir / "corpus_digest.txt"
    digest_path.write_text("\n".join(digest_sections).rstrip() + "\n", encoding="utf-8")

    manifest = {
        "schema_version": "deep-research-corpus-manifest/v4",
        "generated_at": started_at,
        "input_dir": "input",
        "work_dir": "work",
        "digest_rel_path": "work/corpus_digest.txt",
        "digest_mode": digest_mode,
        "ingestion_status": ingestion_status,
        "summary": {
            "total_files": len(files_index),
            "source_files_count": len(primary_sources),
            "source_files_ok_count": ok_primary,
            "source_files_failed_count": len(failed_primary),
            "record_index_files_count": len(record_index_files),
            "metadata_files_count": len(meta_files),
            "structured_records_count": len(all_records),
            "duplicates_detected": len(duplicates),
            "extraction_warnings_count": len(extraction_warnings),
            "total_non_meta_chars": total_non_meta_chars,
        },
        "contract_spec_summary": {
            "case_id": contract_spec.get("case_id"),
            "primary_language": contract_spec.get("primary_language", "en"),
            "output_contract_keys": contract_spec.get("output_contract_keys", []),
            "expected_output_files": contract_spec.get("expected_output_files", []),
            "has_diagram_requirement": contract_spec.get("has_diagram_requirement", False),
        },
        "files": files_index,
        "structured_records": all_records,
        "duplicates": duplicates,
        "extraction_warnings": extraction_warnings,
        "failed_primary_sources": failed_primary,
    }

    manifest_path = work_dir / "corpus_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    append_ledger(
        work_dir / "tool_ledger.jsonl",
        {
            "step_id": "T01",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": "scripts/corpus_indexer.py",
            "params": {"input_dir": "input", "work_dir": "work", "digest_max_chars": digest_max_chars},
            "outputs": ["work/corpus_manifest.json", "work/contract_spec.json", "work/corpus_digest.txt"],
            "status": "completed_with_warnings" if (extraction_warnings or ingestion_status != "ok") else "completed",
            "ingestion_status": ingestion_status,
            "digest_mode": digest_mode,
            "summary": manifest["summary"],
            "warnings": extraction_warnings,
        },
    )
    for idx, ev in enumerate(ocr_events, start=1):
        append_ledger(
            work_dir / "tool_ledger.jsonl",
            {
                "step_id": f"T01-OCR-{idx:02d}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "tool": ev.get("tool", "pdftoppm+tesseract"),
                "params": {"file": ev.get("file")},
                "outputs": [],
                "status": ev.get("status", "completed"),
                "detail": ev,
            },
        )
    return manifest


def main(argv: list[str] | None = None) -> int:
    default_in, default_work = resolve_default_dirs()
    parser = argparse.ArgumentParser(description="Index multi-source research corpus and Harbor contract (v4).")
    parser.add_argument("--input-dir", default=str(default_in), help="Input directory (default auto-detected)")
    parser.add_argument("--work-dir", default=str(default_work), help="Work directory (default auto-detected)")
    parser.add_argument(
        "--digest-max-chars",
        type=int,
        default=DEFAULT_DIGEST_MAX_CHARS,
        help=f"Switch corpus_digest.txt from full to tiered mode above this char count (default {DEFAULT_DIGEST_MAX_CHARS})",
    )
    args = parser.parse_args(argv)

    try:
        manifest = index_corpus(
            pathlib.Path(args.input_dir).resolve(),
            pathlib.Path(args.work_dir).resolve(),
            digest_max_chars=max(2000, int(args.digest_max_chars)),
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps({
        "ok": True,
        "manifest_path": "work/corpus_manifest.json",
        "contract_spec_path": "work/contract_spec.json",
        "digest_path": "work/corpus_digest.txt",
        "digest_mode": manifest["digest_mode"],
        "ingestion_status": manifest["ingestion_status"],
        "summary": manifest["summary"],
        "contract_spec_summary": manifest["contract_spec_summary"],
        "duplicates": manifest["duplicates"],
        "failed_primary_sources": manifest["failed_primary_sources"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
