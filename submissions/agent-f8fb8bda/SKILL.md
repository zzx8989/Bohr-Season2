---
name: deep-research-evidence-synthesis
description: >-
  Source-grounded, reproducible deep research and literature evidence synthesis
  skill for multi-source scientific tasks (systematic review, screening, trend
  analysis, conflict attribution, and bounded proposal evaluation). Supports
  multi-format corpora (PDF with page/table/OCR cascade, DOCX/XLSX/PPTX,
  RIS/NBIB/BibTeX/CSV/JSON/MD/HTML), adaptive full-or-tiered digests with pure-stdlib
  BM25 deduplicated querying, 10-check provenance/numeric/DAG verification
  embedded into output/result.json, and PRISMA-reconciled reporting in <=8-10 steps.
---

# Deep Research & Literature Evidence Synthesis Skill

## 1. Scope, Boundaries & Grounding Contract

**In Scope**:
- Decomposing complex research questions into an acyclic dependency graph (DAG) of verifiable sub-questions with explicit stopping criteria.
- Planning and executing 100% transparent screening/deduplication (`included` / `excluded` / `uncertain`) across all provided sources and bibliographic records.
- Multi-step tool orchestration (indexing, PDF/Office/table extraction, BM25/regex/numeric querying, reconciliation, rendering, verification) with a reproducible tool & search ledger.
- Synthesizing cross-source findings into exact-anchored evidence matrices, axis-attributed conflict analyses, origin-tagged research gaps, and bounded prospective proposals.

**Out of Scope (Do Not Overstep)**:
- Do **not** perform line-by-line single-paper translation, academic copyediting, or full peer-review methodological scoring (consume those outputs only if given as inputs).
- Do **not** fabricate missing literature, infer paper text from filenames/labels, or claim global literature completeness, global novelty, or completed unexecuted experiments.

**Execution Discipline (Target <= 8 Steps for Full Digest / <= 10 Steps for Tiered Large Corpora)**:
- Read `/input/case.json` `output_contract` keys and expected filenames first (automatically extracted in Stage 1).
- **Do NOT read `scripts/*.py`, `templates/*.json`, `examples/*.md`, or `references/*.md`** during normal runs unless troubleshooting an error; every required CLI flag and JSON schema is inline below.
- **Do NOT write throwaway Python scripts** (`build_artifacts.py`, etc.); write `<WORK_DIR>/evidence_bundle.json` directly and run `report_renderer.py --finalize-result` once.
- **Resolve paths dynamically**: `<SKILL_DIR>` is `/skills/weekly-skill` (Harbor) or `.dsh/skills/deep-research-evidence-synthesis` (local `dsh`); scripts auto-detect `./input`, `./app/work`, `./app/output` vs `/input`, `/app/work`, `/app/output`.

---

## 2. Workflow (4-Stage Reproducible Pipeline)

### Stage 1 — Single-Pass Multi-Format Indexing & Contract Extraction (1 Command + 1 Read)

Run `corpus_indexer.py` once:

```bash
python "<SKILL_DIR>/scripts/corpus_indexer.py" --input-dir "<INPUT_DIR>" --work-dir "<WORK_DIR>"
```

Check JSON stdout (`digest_mode`, `ingestion_status`, `contract_spec_summary`, `duplicates`, `failed_primary_sources`), then read `<WORK_DIR>/corpus_digest.txt` (and `<INPUT_DIR>/task.md` only if not already read).

- `corpus_indexer.py` automatically handles PDFs (`pdftotext -layout` -> `pdfplumber` tables -> `fitz` -> `pypdf` -> `pdftoppm+tesseract` OCR cascade with exact `--- PAGE P ---` markers), DOCX/XLSX/PPTX (pure-stdlib XML), RIS/NBIB/ENW/BibTeX, CSV/TSV, JSON/JSONL, HTML, and Markdown.
- It separates metadata (`case.json`, `task.md`), bibliographic record indexes (`records.csv`, `.ris`, `.bib`), and primary source documents (`S01..Sn`), detecting SHA-256/DOI/title duplicates and recording `ingestion_status` (`ok` / `partial` / `failed`).

### Stage 2 — Conditional Targeted Querying (ONLY if `digest_mode == "tiered"`)

- If `digest_mode == "full"`: **skip Stage 2** — all line-numbered source text is already inside `<WORK_DIR>/corpus_digest.txt`.
- If `digest_mode == "tiered"` (large multi-page PDF corpus > 45 KB): write a brief `<WORK_DIR>/research_plan.json` (with `sub_questions` + `depends_on` + `queries`) and execute **one** batch query command:

```bash
python "<SKILL_DIR>/scripts/corpus_query.py" \
  --work-dir "<WORK_DIR>" \
  --plan "<WORK_DIR>/research_plan.json" \
  --top-k 6
```

(Or run targeted ad-hoc queries directly without checking `--help`: `--sq SQ1 --query "terms..." --query "SQ2::terms..." [--source-ids S01,S03] [--numeric-only] [--regex "..."] [--top-k 6] [--reset-log]`.)
Read `<WORK_DIR>/query_hits.txt`. The engine deduplicates passages across sub-questions, reports `marginal_gain_ratio` and `stop_recommended`, logs every query to `work/search_log.json` and `work/tool_ledger.jsonl`, and returns exact `Page P, Lx-Ly` locators.

### Stage 3 — Draft `<WORK_DIR>/evidence_bundle.json` Directly (1 Write)

Write ONE clean JSON object to `<WORK_DIR>/evidence_bundle.json` covering all 6 required synthesis dimensions:

```json
{
  "case_id": "<exact case_id from corpus_digest>",
  "title": "<concise grounded synthesis title>",
  "status": "completed",
  "scope_statement": "Grounded strictly in the N provided primary sources / M records; neither global completeness nor unexecuted experiments are claimed.",
  "executive_summary": "<3-5 crisp sentences separating material facts, bounded inferences, and key gaps>",
  "sub_questions": [
    {
      "sub_question_id": "SQ1",
      "question": "<atomic verifiable sub-question>",
      "dimension": "screening | performance | mechanism | conflict | constraint | gap",
      "depends_on": [],
      "wave": "wave_1_prerequisite | wave_2_parallel | wave_3_synthesis",
      "stopping_criterion": "<concrete stop condition>"
    }
  ],
  "screening_log": [
    {
      "record_id": "R01",
      "source_id": "S01",
      "file_path": "sources/S01_...",
      "title": "<source title>",
      "decision": "included | excluded | uncertain",
      "criteria_matched": ["IC1", "IC2"],
      "reason": "<exact IC/EC rationale; for duplicates cite duplicate_of:R02>"
    }
  ],
  "evidence_matrix": [
    {
      "evidence_id": "E01",
      "sub_question_id": "SQ1",
      "claim_ids": ["C01"],
      "source_id": "S01",
      "file_path": "sources/S01_...",
      "locator": "Page 2, Section 3.1, L42-L45",
      "verbatim_anchor": "<short exact verbatim phrase copied from corpus_digest.txt or query_hits.txt>",
      "extracted_finding": "<normalized finding with exact numbers and units matching source>",
      "evidence_type": "material_fact | quantitative_metric | protocol_constraint",
      "strength": "high | medium | low | indirect",
      "applicability_boundary": "<exact condition, temperature, pressure, cohort, or scope>"
    }
  ],
  "claims": [
    {
      "claim_id": "C01",
      "claim_type": "material_fact | bounded_inference",
      "statement": "<specific bounded conclusion; every measured number must trace to linked evidence>",
      "evidence_ids": ["E01", "E02"],
      "strength": "high | medium | low",
      "boundary": "<explicit regime where C01 holds>"
    }
  ],
  "conflicts": [
    {
      "conflict_id": "CF01",
      "conflict_axis": "experimental_condition | dataset_or_population | metric_definition | method_assumption | timeframe",
      "side_a": "E01 (S01): <exact value & condition>",
      "side_b": "E05 (S03): <exact value & condition>",
      "strength_comparison": "<directness/rigor comparison>",
      "resolution": "reconciled_by_condition | unresolved_with_boundary",
      "applicability_conditions": "<exact regime where side A vs side B applies — never just 'remains controversial'>"
    }
  ],
  "research_gaps": [
    {
      "gap_id": "G01",
      "gap_origin": "corpus_boundary_gap | methodological_gap | conflicting_evidence_gap | prospective_protocol_unexecuted",
      "description": "<specific gap anchored to source/evidence/conflict IDs>",
      "supporting_refs": ["S05", "CF01"],
      "bounded_next_step": "<concrete prospective step without claiming completion>"
    }
  ],
  "bounded_proposal": {
    "protocol_status": "PROSPECTIVE_NOT_EXECUTED",
    "summary": "<bounded next-stage screening or verification plan>",
    "candidate_queries": ["<copy verbatim from protocol source if provided>"],
    "constraints": {},
    "validation_plan": []
  },
  "uncertainty": [
    "<explicit corpus boundary, unexecuted protocol, failed PDF, or methodological limitation>"
  ]
}
```

**Drafting Discipline**:
- Screen **100% of records in index tables (logging duplicates as `excluded` under `EC1`) and 100% of primary source documents**; never invent synthetic rows for `records.csv` itself.
- Build a **non-flat acyclic DAG** (`wave_1_prerequisite` -> `wave_2_parallel` -> `wave_3_synthesis`) where every sub-question links to evidence or an explicit `corpus_boundary_gap`.
- **Comparative & Terminology Fidelity**: Cross-check all included sources before any superlative ("best", "highest", "no data for X"); capture all comparator/control rows in multi-row tables with untruncated anchors; ensure every metric cited in `claims`/`conflicts` traces to a dedicated linked `evidence_id` from that same source; preserve exact source terms (never narrow `"toxic gas"` into `"H2S"` if source says `"toxic gas"`).
- **Use canonical keys above** (`sub_questions`, `conflicts`, etc.); include any extra custom keys listed in `contract_spec.json` directly at top level so `report_renderer.py` populates 100% of `output_contract`.

### Stage 4 — Single-Shot Render, Reconcile, Finalize & 10-Check Verify (1 Command)

```bash
python "<SKILL_DIR>/scripts/report_renderer.py" \
  --bundle "<WORK_DIR>/evidence_bundle.json" \
  --input-dir "<INPUT_DIR>" \
  --work-dir "<WORK_DIR>" \
  --output-dir "<OUTPUT_DIR>" \
  --finalize-result
```

This single command automatically:
1. Syncs bidirectional `claims <-> evidence_matrix` links (`link_asymmetry_count == 0`);
2. Computes PRISMA-reconciled counts (`total_records_screened == included + excluded + uncertain`) and preserves primary source inclusion precedence over duplicate records;
3. Renders `output/deep_research_report.md` (pipe-escaped tables + embedded Mermaid DAG & PRISMA flow + reproducible search/tool ledger), `output/evidence_matrix.csv`, `output/screening_log.csv`, plus any contract-requested custom filenames (and paired `.svg` + rendered `.png` preview **only** when required by `output_contract` or `--emit-diagram`);
4. Assembles contract-complete `output/result.json` with separated `parse_status` and `status`, runs the 10-check `evidence_verifier` in-process, and embeds the structured `verification` audit directly into `output/result.json`.

---

## 3. Validation (10 Automated Checks Embedded in `output/result.json`)

Inspect Stage 4 JSON stdout (`verification.checks_passed`, `warnings_count`, `repair_hints`):
1. **`C01_contract_coverage`**: `result.json` valid JSON, `case_id` exact match, 100% `output_contract` keys non-null.
2. **`C02_screening_reconciliation`**: 100% primary sources screened; PRISMA identity holds (`total == included + excluded + uncertain`).
3. **`C03_quote_grounding`**: Every `evidence_matrix` item maps to a real source and verifies verbatim/normalized anchor.
4. **`C04_numeric_provenance`**: Every measured scientific number in `extracted_finding` and `claims` traces to linked source/anchor text.
5. **`C05_pdf_page_bounds`**: Cited PDF page numbers fall within `[1, page_count]` and align with the matched anchor page.
6. **`C06_claim_traceability_symmetry`**: Every claim has >=1 valid `evidence_id`, `link_asymmetry_count == 0`, and no silent excluded-source efficacy leakage.
7. **`C07_subquestion_dag_coverage`**: `depends_on` forms an acyclic structured DAG and every sub-question has evidence or an explicit gap.
8. **`C08_conflict_attribution`**: Every conflict has dual-side evidence, `conflict_axis`, and concrete `applicability_conditions` (anti-handwave).
9. **`C09_gap_and_anti_overclaim`**: Every gap carries valid `gap_origin` + `supporting_refs`; zero global-completeness or completed-experiment overclaims.
10. **`C10_hygiene_and_deliverables`**: Zero placeholders (`TODO/TBD/???`), zero temp-path leaks, all expected files present, and no orphaned `.svg` lacking a `.png`/`.pdf` preview.

- If `ok == true` and `warnings_count == 0` (`10/10` pass): **finish immediately**.
- If any warning appears (`numeric_mismatches`, `unmatched_quote`, `pdf_page_issues`, `missing_contract_keys`), repair ONLY those fields in `<WORK_DIR>/evidence_bundle.json` and re-run Stage 4 **at most once**.

---

## 4. Failure Modes & Recovery Table

| Failure Symptom | Root Cause | Required Action |
|---|---|---|
| `ingestion_status == "partial"` or `"pdf_unavailable"` | Scanned image-only PDF without OCR binary, or corrupted binary | Never guess contents. Mark source `"uncertain"` (`reason: "unreadable_pdf_extraction_failed"`), log in `uncertainty`, set `status: "partial"` only if essential to core question. |
| `digest_mode == "tiered"` (large corpus > 45 KB) | Multi-page PDFs exceed single-read budget | Do not dump raw files one-by-one. Run `corpus_query.py --plan work/research_plan.json` once to fetch deduplicated page/line windows. |
| Zero hits for a sub-question | Concept absent from bounded corpus | Broaden synonyms once via `corpus_query.py`; if still 0 hits, record `corpus_boundary_gap` citing exact tested queries and keep `status: "completed"`. |
| `C04_numeric_provenance` or `C05_pdf_page_bounds` warning | Number typo, unit drift, or wrong PDF page cited | Check exact line in `corpus_digest.txt` / `query_hits.txt`, fix number/page, re-run Stage 4 once. |
| Duplicate DOI / record index (`R10` duplicates `R02`) | Multi-database export overlap | Log duplicate as `excluded` (`EC1`, `duplicate_of:R02`); `report_renderer.py` preserves primary source `included` precedence automatically. |
| Extra/unfamiliar `output_contract` keys or custom filenames | Contract variant across evaluation cases | Populate top-level keys in `evidence_bundle.json` with grounded type-matched values; `report_renderer.py` syncs expected filenames and preserves extra keys without failing. |
| Unexecuted prospective protocol / offline network limit | External database search or experiment not run in sandbox | Preserve candidate queries/constraints verbatim, tag `PROSPECTIVE_NOT_EXECUTED`, keep `status: "completed"` for bounded synthesis. |

---

## 5. Execution Budget & Status Honesty Guardrails

- **Hard Runtime Budget**: 64 model requests / 900 seconds / 16,384 tokens per response (including reasoning). If approaching 60% of budget, immediately write `<WORK_DIR>/evidence_bundle.json` and run Stage 4 so valid partial/complete deliverables are persisted early.
- **Separated Status Discipline (`parse_status` vs `status`)**:
  - Set `status = "completed"` when all deliverables and `output_contract` fields are validly produced from readable inputs; **never** falsely downgrade `"completed"` to `"partial"` merely because the bounded corpus has inherent research gaps or unexecuted prospective protocols.
  - Use `status = "partial"` strictly when a required source genuinely failed to parse (`parse_status != "ok"`) or a required deliverable could not be completed.

---

## 6. Bundled Resources (On-Demand Reference Only)

- **Runtime requirement**: Python 3.10+ standard library only (zero mandatory third-party packages; optional `pdftotext`, `pdfplumber`, `fitz`, `pypdf`, `pdftoppm+tesseract`, `matplotlib` auto-detected when available).
- **Scripts**: [scripts/corpus_indexer.py](scripts/corpus_indexer.py), [scripts/corpus_query.py](scripts/corpus_query.py), [scripts/evidence_verifier.py](scripts/evidence_verifier.py), [scripts/report_renderer.py](scripts/report_renderer.py).
- **Reference, Templates & Illustrative Example**: [references/methodology-and-recovery.md](references/methodology-and-recovery.md), [templates/research_plan_template.json](templates/research_plan_template.json), [templates/evidence_bundle_template.json](templates/evidence_bundle_template.json), [examples/minimal_example.md](examples/minimal_example.md).
