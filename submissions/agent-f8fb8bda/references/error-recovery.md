# Error Recovery & Edge-Case Playbook

This playbook ensures reliable completion under imperfect inputs, tool failures, contract variations, and execution budgets.

---

## 1. PDF Extraction Failures or Scanned PDFs

- `corpus_indexer.py` automatically tries `pdftotext`, `fitz` (PyMuPDF), `pypdf`, and `PyPDF2` in order.
- If a PDF returns empty text (`extraction_method == "pdf_unavailable"`):
  1. Check if `pdftoppm` + `tesseract` (OCR) are available in the environment; if so, render pages to `<WORK_DIR>/ocr_pages/`, run OCR, save numbered text to `<WORK_DIR>/extracted_text/`, and log the retry step in `work/tool_ledger.jsonl`.
  2. If neither text extraction nor OCR succeeds, **do not fabricate the PDF's contents** from its filename or metadata. Mark that source's screening decision as `"uncertain"` with reason `"unreadable_pdf_extraction_failed"`, record it in `uncertainty`, and set `result.json["status"] = "partial"` only if that source is essential to the core research question.

## 2. Empty Search / Zero-Hit Sub-Question

- If a planned sub-question finds zero supporting passages inside the bounded corpus:
  1. Broaden terminology once (synonyms, abbreviations, method names, Chinese/English equivalents) against `<WORK_DIR>/extracted_text/`.
  2. If still zero hits, record an explicit `"no_evidence_in_corpus"` finding for that sub-question and create a `corpus_boundary_gap` entry citing the exact queries tested—do **not** invent filler citations.
  3. Keep `status = "completed"` (an honest negative finding over a bounded corpus is a complete synthesis, not an execution failure).

## 3. Duplicate or Contradictory Records

- Inspect `corpus_manifest.json["duplicates"]` (SHA-256 exact duplicates, DOI duplicates, normalized title duplicates).
- Keep one canonical record in `included`/`excluded` and log every duplicate explicitly in `screening_log` with `decision = "excluded"`, `reason = "duplicate_of:<canonical_record_id>"` so total screened records still equal 100% of input records.

## 4. Unknown or Variant `output_contract` Keys

- Official or stress-test cases may add extra keys to `case.json["output_contract"]` (e.g., custom counters, nested metadata objects, or optional notes).
- **Never** raise a fatal error or downgrade `status` to `"partial"` simply because an `output_contract` key is unfamiliar.
- Preserve every key verbatim in `output/result.json`:
  - Derive its value from verified corpus/bundle metrics if semantically clear;
  - Otherwise use the exact type-compatible default from `output_contract` (e.g., `0`, `""`, `[]`, `{}`) and document the mapping cleanly in `change_records`.

## 5. Missing `case.json` or Malformed Input Metadata

- If `case.json` is absent or partially malformed, fall back to `input/task.md` and all non-metadata files in `input/` as ground truth, record the issue in `uncertainty`, and still deliver full `result.json`, `deep_research_report.md`, `evidence_matrix.csv`, and `screening_log.csv`.

## 6. Execution Budget Protection (64 Requests / 900s)

- Single-pass indexing (`corpus_indexer.py`) replaces 10–20 exploratory file-read turns with 1 command.
- Read numbered snapshots in batches (or search across `work/extracted_text/` with Python) rather than issuing one shell command per file.
- If approaching 60% of step or time budget, immediately write the current verified `evidence_bundle.json`, run `report_renderer.py`, write a complete valid `output/result.json`, and run `evidence_verifier.py`, then refine in remaining steps.
