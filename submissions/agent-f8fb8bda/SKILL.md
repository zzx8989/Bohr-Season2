---
name: deep-research-evidence-synthesis
description: >-
  Contract-first, reproducible deep research and literature evidence synthesis
  skill for multi-source scientific tasks (systematic review, screening, trend
  analysis, conflict attribution, and bounded proposal evaluation). Uses
  reading-order-safe PDF/Office/bibliographic extraction (PyMuPDF/pdfplumber/
  DOCX/XLSX/PPTX/RIS/BibTeX), 160 KB full-or-tiered digests with non-hiding
  bilingual BM25 querying, automatic reproducible search-plan auditing, explicit
  3-way epistemic separation, and 12-check provenance/anti-empty-shell
  verification embedded in result.json (target <= 6-8 steps).
---

# Deep Research & Literature Evidence Synthesis Skill (v4.0)

## 1. Scope, Boundaries & Grounding Discipline

**In Scope**:
- Decomposing complex research questions into an acyclic dependency graph (DAG) of verifiable sub-questions with explicit `source_scope`, `queries`, and `stopping_criterion`.
- Executing 100% transparent screening & deduplication (`included` / `excluded` / `uncertain`) across every primary source file and bibliographic record.
- Orchestrating multi-format ingestion, reproducible BM25/regex querying, reconciliation, analytical synthesis, and 12-check self-verification with workspace-relative audit logs.
- Delivering source-anchored evidence matrices, per-sub-question analytical syntheses, explicit 3-way epistemic separation (**material facts / bounded inferences / undetermined**), axis-attributed conflict analyses, and bounded prospective proposals.

**Out of Scope**:
- Line-by-line single-paper translation, academic copyediting, or full peer-review methodological scoring.
- Fabricating unreadable/missing literature, inferring content from filenames, or claiming global completeness, global novelty, or completed unexecuted experiments.

**Execution Discipline (Contract-First, Target <= 6-8 Steps)**:
- Inspect `/input/case.json` `output_contract` and `/input/task.md` **first** via Stage 1 (`work/contract_spec.json`).
- **Do NOT read `scripts/*.py`, `templates/*.json`, `examples/*.md`, or `references/*.md`** during normal runs unless troubleshooting an error; every required CLI flag and JSON schema is inline below.
- **Do NOT write throwaway Python scripts** (`build_artifacts.py`, etc.); write `<WORK_DIR>/evidence_bundle.json` directly and run `report_renderer.py --finalize-result` once.
- **Resolve paths dynamically**: `<SKILL_DIR>` is `/skills/weekly-skill` (Harbor) or `.dsh/skills/deep-research-evidence-synthesis` (local `dsh`). Scripts auto-detect `./input`, `./app/work`, `./app/output` vs `/input`, `/app/work`, `/app/output`.

---

## 2. Workflow (4-Stage Contract-First Pipeline)

### Stage 1 — Single-Pass Indexing & Contract Extraction (1 Command + 1 Read)

```bash
python "<SKILL_DIR>/scripts/corpus_indexer.py" --input-dir "<INPUT_DIR>" --work-dir "<WORK_DIR>"
```

Check stdout JSON (`digest_mode`, `ingestion_status`, `contract_spec_summary`, `duplicates`, `failed_primary_sources`), then read `<WORK_DIR>/contract_spec.json` and `<WORK_DIR>/corpus_digest.txt` (plus `<INPUT_DIR>/task.md` if not yet read).

- **PDF extraction**: Prioritizes `pymupdf` (block-ordered reading order, safe for 2-column academic papers so quotes remain verbatim contiguous) + `pdfplumber` tables -> `pdfplumber` -> `pypdf` -> `pdftotext` (without `-layout`) -> `pdftoppm+tesseract` OCR cascade with exact `--- PAGE P ---` markers.
- **Multi-format support**: Pure-stdlib XML for `.docx` (with tables), `.xlsx` (multi-sheet), `.pptx`; `.ris`/`.nbib`/`.enw`/`.bib`/`.csv`/`.tsv`/`.json`/`.jsonl`/`.html`/`.md`.
- **Smart record-index classification**: Detects bibliographic catalogs across flexible filenames/aliases (`file_path`, `source_file`, `pdf_path`, etc.) and isolates experimental meta-tables from the duplicate-detection pool.
- **Language & deliverable detection**: Detects `primary_language` (`"zh"` / `"en"`) and scans `case.json` + `task.md` for declared output files (filtering out existing input files).
- **160 KB full-digest threshold**: Most 9-source / 10-record multi-page corpora stay in `digest_mode == "full"` for zero-loss single-read synthesis; corpora `> 160,000` chars enter `tiered` mode while preserving outline, first 40 lines, **all `[TABLE ...]` blocks**, and last 25 lines.

### Stage 2 — Conditional Targeted Querying (ONLY if `digest_mode == "tiered"`)

- If `digest_mode == "full"`: **skip Stage 2** — `report_renderer.py --finalize-result` automatically executes every sub-question's `queries` via `corpus_query.py` to persist a genuine, reproducible `work/research_plan.json` and `work/search_log.json` with zero extra LLM turns.
- If `digest_mode == "tiered"`: run **one** batch query command:

```bash
python "<SKILL_DIR>/scripts/corpus_query.py" \
  --work-dir "<WORK_DIR>" \
  --top-k 6 \
  --query "SQ1::<terms>" \
  --query "SQ2::<terms>"
```

(Or pass `--plan "<WORK_DIR>/research_plan.json"`; optional: `--source-ids S01,S03`, `--numeric-only`, `--regex "<pat>"`, `--append-hits`, `--reset-log`.)
Table blocks stay intact, per-query output budgets prevent tail truncation, every batch is saved to `work/query_hits_batch_NN.txt`, and shared tables are **never hidden** from later sub-questions (they are annotated `[previously_seen_in: SQx]`). Read `<WORK_DIR>/query_hits.txt`.

### Stage 3 — Draft `<WORK_DIR>/evidence_bundle.json` Directly (1 Write)

Read `contract_spec.json["output_contract_raw"]` carefully and draft ONE clean JSON object covering all 6 core synthesis dimensions **plus every custom top-level key requested by `case.json["output_contract"]`** (never leave custom keys as empty `{}`, `[]`, or `""`, and never echo raw schema description strings):

```json
{
  "case_id": "<exact case_id from contract_spec.json>",
  "title": "<concise grounded synthesis title matching primary_language>",
  "status": "completed",
  "scope_statement": "Grounded strictly in the N provided primary sources / M records; neither global completeness nor unexecuted experiments are claimed.",
  "executive_summary": "<3-6 crisp sentences summarizing regime-conditional conclusions, key quantitative comparisons, and limits>",
  "sub_questions": [
    {
      "sub_question_id": "SQ1",
      "question": "<atomic verifiable sub-question>",
      "dimension": "screening | performance | mechanism | conflict | constraint | gap",
      "depends_on": [],
      "wave": "wave_1_prerequisite | wave_2_parallel | wave_3_synthesis",
      "source_scope": "all_provided_sources | S01,S02",
      "queries": ["<executable search query terms>"],
      "stopping_criterion": "<concrete stop condition>"
    }
  ],
  "sub_question_answers": [
    {
      "sub_question_id": "SQ1",
      "answer": "<substantive analytical synthesis with quantitative comparisons and inline [S01, Page 2, L14] citations>"
    }
  ],
  "epistemic_separation": {
    "material_facts": ["<directly observed source facts with exact values and [E01]>"],
    "bounded_inferences": ["<cross-source reasoned inferences stating regime limits>"],
    "undetermined": ["<what cannot be determined from the bounded corpus or unexecuted protocols>"]
  },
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
      "verbatim_anchor": "<short exact verbatim phrase copied from extracted text>",
      "extracted_finding": "<normalized finding with exact numbers and units matching source>",
      "evidence_type": "material_fact | quantitative_metric | protocol_constraint",
      "strength": "high | medium | low | indirect",
      "applicability_boundary": "<exact condition, temperature, pressure, split, cohort, or scope>"
    }
  ],
  "claims": [
    {
      "claim_id": "C01",
      "claim_type": "material_fact | bounded_inference",
      "statement": "<specific bounded conclusion; every measured number must trace to linked evidence>",
      "evidence_ids": ["E01"],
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
- Screen **100% of records in bibliographic index tables (duplicates as `excluded` under `EC1`) and 100% of primary source documents**.
- Build a **non-flat acyclic DAG** (`wave_1_prerequisite` -> `wave_2_parallel` -> `wave_3_synthesis`) with substantive `sub_question_answers` (do NOT rely only on a 3-sentence summary).
- Preserve exact terms and comparator rows across all included sources before stating any superlative; copy verbatim anchors directly from extracted text.
- Populate every extra custom key listed in `contract_spec.json["output_contract_raw"]` at top level of `evidence_bundle.json`.

### Stage 4 — Single-Shot Render, Audit Replay, Finalize & 12-Check Verify (1 Command)

```bash
python "<SKILL_DIR>/scripts/report_renderer.py" \
  --bundle "<WORK_DIR>/evidence_bundle.json" \
  --input-dir "<INPUT_DIR>" \
  --work-dir "<WORK_DIR>" \
  --output-dir "<OUTPUT_DIR>" \
  --finalize-result
```

This single command:
1. Auto-runs reproducible `corpus_query` audit logging (`work/research_plan.json` + `work/search_log.json`) if not already executed in Stage 2;
2. Syncs bidirectional `claims <-> evidence_matrix` links (`link_asymmetry_count == 0`) and preserves primary source inclusion precedence over duplicate records;
3. Renders language-aware (`zh` / `en`) `deep_research_report.md` (with per-SQ synthesis, 3-way epistemic separation table, PRISMA reconciliation, embedded Mermaid DAG/PRISMA flowcharts, case-specific custom sections, and audit ledger), `evidence_matrix.csv`, `screening_log.csv`, plus contract-requested `.md`/`.csv`/`.tsv`/`.json` aliases and paired `.svg`+`.png` previews **only** when required by contract or `--emit-diagram`;
4. Assembles contract-complete `output/result.json` (never overwriting structured lists/dicts with prose summaries when `output_contract` values are description strings!), runs the 12-check `evidence_verifier`, and embeds `verification` + final `T-VERIFY` `change_records` inside `result.json`.

---

## 3. Validation (12 Automated Non-Blocking Checks)

Inspect Stage 4 stdout (`verification.checks_passed`, `checks`, `warnings`, `repair_hints`):
1. **`C01_contract_coverage`**: Valid JSON, exact `case_id`, all `output_contract` keys present, non-empty (anti-empty-shell), and not echoed schema description strings.
2. **`C02_screening_reconciliation`**: 100% primary sources screened; PRISMA identity holds (`total == included + excluded + uncertain`).
3. **`C03_quote_grounding`**: Every `evidence_matrix` anchor verifies against extracted source text.
4. **`C04_numeric_provenance`**: Every measured scientific number in `extracted_finding` and `claims` traces to linked source/anchor text.
5. **`C05_pdf_page_bounds`**: Cited PDF page numbers fall within `[1, page_count]` and align with matched anchor page.
6. **`C06_claim_traceability_symmetry`**: Every claim has >=1 valid `evidence_id`, `link_asymmetry_count == 0`, and zero silent excluded-source efficacy leakage.
7. **`C07_subquestion_dag_coverage`**: Acyclic structured DAG and every sub-question covered by evidence/search/gap.
8. **`C08_conflict_attribution`**: Dual-side evidence, `conflict_axis`, and concrete `applicability_conditions` (anti-handwave).
9. **`C09_gap_and_anti_overclaim`**: Valid `gap_origin` + `supporting_refs`; zero global-completeness or completed-experiment overclaims.
10. **`C10_hygiene_and_deliverables`**: Zero placeholders/temp-path leaks, all expected files present, no orphaned `.svg` lacking `.png`/`.pdf` preview.
11. **`C11_search_plan_reproducibility`**: Sub-questions define executable `queries` + `stopping_criterion` and `work/search_log.json` contains reproducible runs.
12. **`C12_epistemic_separation`**: Explicit separation of `material_facts`, `bounded_inferences`, and `undetermined`/`uncertainty`.

- If `checks_passed == 12` and `warnings_count == 0`: **finish immediately**.
- If any soft warning appears, repair ONLY the flagged fields in `<WORK_DIR>/evidence_bundle.json` and re-run Stage 4 **at most once**.

---

## 4. Failure Modes & Recovery Table

| Failure Symptom | Root Cause | Required Action |
|---|---|---|
| `ingestion_status == "partial"` or `"pdf_unavailable"` | Image-only scanned PDF without OCR binary, or corrupted binary | Never fabricate contents. Mark source `"uncertain"` (`unreadable_pdf_extraction_failed`), log in `uncertainty`, set `status: "partial"` only if essential source failed. |
| `digest_mode == "tiered"` (corpus > 160 KB) | Very large multi-paper PDF bundle | Use preserved tables/outline in `corpus_digest.txt`, then run one `corpus_query.py` batch across all SQs (tables stay intact; no cross-SQ hiding). |
| `C01` flags `empty_contract_keys` | Custom `output_contract` key not populated in bundle | Add grounded content for that exact top-level key in `evidence_bundle.json` and re-run Stage 4 once. |
| `C04_numeric_provenance` or `C05_pdf_page_bounds` warning | Number typo, unit drift, or wrong PDF page | Check exact line in extracted snapshot / `query_hits.txt`, fix number/page, re-run Stage 4 once. |
| Duplicate DOI / record (`R10` duplicates `R02`) | Multi-database export overlap | Log duplicate as `excluded` (`EC1`, `duplicate_of:R02`); primary source `included` precedence is preserved automatically. |
| Unexecuted prospective protocol | External search or experiment not run in sandbox | Preserve candidate queries/constraints verbatim, tag `PROSPECTIVE_NOT_EXECUTED`, keep `status: "completed"`. |

---

## 5. Execution Budget & Status Honesty Guardrails

- **Hard Budget**: 64 model requests / 900 seconds / 16,384 tokens per response (including reasoning). At 60% budget, immediately persist `evidence_bundle.json` and run Stage 4.
- **Separated Status**: Keep `status = "completed"` when all deliverables and contract fields are validly produced from readable inputs; never self-downgrade to `"partial"` merely for bounded corpus gaps or unexecuted prospective protocols. Use `"partial"` strictly when required input files genuinely failed to parse (`parse_status != "ok"`).

---

## 6. Bundled Resources (On-Demand Only)

- **Runtime**: Python 3.10+ stdlib only (optional `pymupdf`, `pdfplumber`, `pypdf`, `pdftotext`, `pdftoppm+tesseract`, `matplotlib` auto-detected).
- **Scripts**: [scripts/corpus_indexer.py](scripts/corpus_indexer.py), [scripts/corpus_query.py](scripts/corpus_query.py), [scripts/evidence_verifier.py](scripts/evidence_verifier.py), [scripts/report_renderer.py](scripts/report_renderer.py).
- **Docs/Templates**: [references/methodology-and-recovery.md](references/methodology-and-recovery.md), [templates/research_plan_template.json](templates/research_plan_template.json), [templates/evidence_bundle_template.json](templates/evidence_bundle_template.json), [examples/minimal_example.md](examples/minimal_example.md).
