# Deep Research & Literature Evidence Synthesis Skill (`agent-f8fb8bda`, v4.0)

A reusable Harbor-compatible Agent Skill (v4.0) for contract-first, reproducible multi-step deep research, reading-order-safe multi-format corpus ingestion, DAG-driven retrieval planning, PRISMA-reconciled systematic screening, explicit 3-way epistemic separation, conflict attribution, and 12-check provenance/anti-empty-shell verification.

---

## 1. Architecture & Components (12 UTF-8 LF Text Files)

| Component | Path | Role |
|---|---|---|
| **Skill Playbook** | [SKILL.md](SKILL.md) | 4-stage Contract-First pipeline (target `<= 6-8` steps), inline schema, 12-check validation, failure-mode table, and budget guardrails |
| **Multi-Format Corpus Indexer** | [scripts/corpus_indexer.py](scripts/corpus_indexer.py) | Prioritizes reading-order `pymupdf` (safe for 2-column academic PDFs) + `pdfplumber` tables with non-layout `pdftotext` and OCR fallback; pure-stdlib XML for `.docx`/`.xlsx`/`.pptx`; flexible bibliographic catalog detection (`file_path`/`source_file`/etc.); language & deliverable detection; `160 KB` full-or-table-preserving tiered digest |
| **Targeted Query Engine** | [scripts/corpus_query.py](scripts/corpus_query.py) | Pure-stdlib bilingual (EN + CJK) BM25 + regex + numeric query engine preserving intact table blocks, non-hiding cross-SQ annotations (`previously_seen_in`), per-query budgets without tail truncation, batch hit archiving, and deterministic audit replay |
| **12-Check Provenance Verifier** | [scripts/evidence_verifier.py](scripts/evidence_verifier.py) | Non-blocking 12-check deterministic audit (`C01`–`C12`): anti-empty-shell contract coverage, PRISMA reconciliation, verbatim anchors, scientific numeric provenance, PDF page bounds, bidirectional claim symmetry, DAG acyclicity, anti-handwave conflicts, gap origins/anti-overclaim, hygiene & paired previews, reproducible search plan, and 3-way epistemic separation |
| **SSOT Renderer & Finalizer** | [scripts/report_renderer.py](scripts/report_renderer.py) | Single-shot `--finalize-result`: auto-runs reproducible `corpus_query` audit when missing, preserves structured data even when `output_contract` values are description strings, renders language-aware (`zh`/`en`) report with per-SQ synthesis + 3-way epistemic separation + Mermaid DAG/PRISMA + case-specific sections, emits `.md`/`.csv`/`.tsv`/`.json` and paired `.svg`+`.png` previews when requested, and embeds 12-check verification in `result.json` |
| **Reference, Templates & Example** | [references/methodology-and-recovery.md](references/methodology-and-recovery.md), [templates/research_plan_template.json](templates/research_plan_template.json), [templates/evidence_bundle_template.json](templates/evidence_bundle_template.json), [examples/minimal_example.md](examples/minimal_example.md) | Epistemic rubric, recovery playbook, reusable templates, and clearly marked illustrative example |
| **Submission & Repo Metadata** | [SUBMISSION.md](SUBMISSION.md), [GITHUB_URL.txt](GITHUB_URL.txt) | Contest submission summary and public slash-free GitHub verification URL |

---

## 2. Requirements & Optional Enhancements

- **Mandatory**: Python 3.10+ standard library only (zero mandatory third-party packages).
- **Optional auto-detected enhancements**: `pymupdf` (`fitz`), `pdfplumber`, `pypdf`, `pdftotext` / `pdfinfo` / `pdftoppm` (Poppler), `tesseract`, and `matplotlib`.
- **Zero external network calls or API keys** required.

---

## 3. Quick Invocation

```bash
# Stage 1: Single-pass index + contract_spec.json + full/tiered corpus_digest.txt
python scripts/corpus_indexer.py --input-dir /input --work-dir /app/work

# Stage 2 (only if digest_mode == "tiered" on corpora > 160 KB):
python scripts/corpus_query.py --work-dir /app/work --top-k 6 --query "SQ1::..." --query "SQ2::..."

# Stage 3: Write /app/work/evidence_bundle.json per SKILL.md (including any custom output_contract keys)

# Stage 4: Single-shot audit replay, sync, render, assemble result.json, and 12-check verify
python scripts/report_renderer.py \
  --bundle /app/work/evidence_bundle.json \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output \
  --finalize-result
```
