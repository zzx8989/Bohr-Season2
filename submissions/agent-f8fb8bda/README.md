# Deep Research & Literature Evidence Synthesis Skill (`agent-f8fb8bda`)

A reusable Harbor-compatible Agent Skill (v3.0) for structured multi-step deep research, multi-format corpus ingestion, DAG-driven retrieval planning, PRISMA-reconciled systematic screening, exact-source & numeric provenance verification, conflict attribution, and bounded literature synthesis.

---

## 1. Architecture & Components (12 UTF-8 Text Files)

| Component | Path | Role |
|---|---|---|
| **Skill Playbook** | [SKILL.md](SKILL.md) | 4-stage pipeline (`<=8-10` target steps), scope boundaries, 10-check validation, failure-mode table, and budget guardrails |
| **Multi-Format Corpus Indexer** | [scripts/corpus_indexer.py](scripts/corpus_indexer.py) | Single-pass indexing separating metadata, bibliographic record tables, and primary sources; extracts PDFs (`pdftotext`/`pdfplumber` tables/`fitz`/`pypdf`/`pdftoppm+tesseract` OCR cascade with `--- PAGE P ---` markers), pure-stdlib XML for `.docx`/`.xlsx`/`.pptx`, `.ris`/`.nbib`/`.enw`/`.bib`/`.csv`/`.json`/`.html`/`.md`; auto-switches `full` vs `tiered` digest (`45 KB` threshold); tracks `ingestion_status` (`parse_status`) |
| **Targeted Query Engine** | [scripts/corpus_query.py](scripts/corpus_query.py) | Pure-stdlib bilingual (EN + CJK) BM25 + regex + numeric query engine executing DAG sub-questions in topological order with cross-subquestion passage deduplication, marginal-gain stopping recommendations, and reproducible `work/search_log.json` + `work/tool_ledger.jsonl` logging |
| **10-Check Provenance Verifier** | [scripts/evidence_verifier.py](scripts/evidence_verifier.py) | Non-blocking 10-check deterministic audit (`C01`–`C10`): contract coverage, PRISMA count reconciliation, verbatim anchors, scientific numeric provenance, PDF page bounds, bidirectional claim-evidence symmetry, sub-question DAG acyclicity/coverage, anti-handwave conflict checks, gap-origin/anti-overclaim checks, hygiene & paired SVG/PNG preview checks; separates `parse_status` vs `case_status` |
| **SSOT Renderer & Finalizer** | [scripts/report_renderer.py](scripts/report_renderer.py) | Single-shot `--finalize-result`: syncs bidirectional links, preserves primary source inclusion precedence over duplicates, embeds Mermaid DAG & PRISMA reconciliation flowcharts into `deep_research_report.md`, writes `evidence_matrix.csv` / `screening_log.csv` + contract-requested custom filenames (and paired `.svg`+`.png` only when requested), assembles contract-complete `output/result.json`, and embeds the 10-check `verification` audit inside `result.json` |
| **Reference, Templates & Example** | [references/methodology-and-recovery.md](references/methodology-and-recovery.md), [templates/research_plan_template.json](templates/research_plan_template.json), [templates/evidence_bundle_template.json](templates/evidence_bundle_template.json), [examples/minimal_example.md](examples/minimal_example.md) | Epistemic rubric, conflict/gap taxonomy, failure-recovery playbook, reusable JSON templates, and clearly marked illustrative example |
| **Submission & Repo Metadata** | [SUBMISSION.md](SUBMISSION.md), [GITHUB_URL.txt](GITHUB_URL.txt) | Contest submission summary and public GitHub verification URL |

---

## 2. Requirements & Optional Enhancements

- **Mandatory dependencies**: **Python 3.10+ standard library only** (`pip install` is not required; all 4 scripts run cleanly in bare stdlib environments).
- **Optional auto-detected enhancements** (preinstalled in Harbor containers): `pdftotext` / `pdfinfo` / `pdftoppm` (Poppler), `pdfplumber`, `fitz` (PyMuPDF), `pypdf`, `tesseract` (OCR fallback for scanned PDFs), and `matplotlib` (high-DPI PNG preview when contract requests diagram outputs).
- **Zero external network calls or API keys** are required.

---

## 3. Quick Invocation

```bash
# Stage 1: Single-pass index + full or tiered work/corpus_digest.txt
python scripts/corpus_indexer.py --input-dir /input --work-dir /app/work

# Stage 2 (only if digest_mode == "tiered" on large PDF corpora):
python scripts/corpus_query.py --work-dir /app/work --plan /app/work/research_plan.json --top-k 6

# Stage 3: Write /app/work/evidence_bundle.json per SKILL.md

# Stage 4: Single-shot sync, render, assemble output/result.json, and embed 10-check verification
python scripts/report_renderer.py \
  --bundle /app/work/evidence_bundle.json \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output \
  --finalize-result
```

---

## 4. Scope & Limitations

- Grounded strictly in the provided input corpus; never claims global literature completeness, global novelty, or completed unexecuted experiments.
- Does not replace full-text translation, academic copyediting, or domain-specific wet-lab/clinical validation.
- Image-only scanned PDFs without an installed OCR binary are honestly logged as `pdf_unavailable` (`parse_status: "partial"`) in `uncertainty` rather than guessed.
