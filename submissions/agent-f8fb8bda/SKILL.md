---
name: deep-research-evidence-synthesis
description: >-
  High-efficiency, source-grounded deep research and literature evidence synthesis
  skill for Harbor scientific tasks. Indexes multi-source corpora into a single
  line-numbered digest in one pass, builds dependency-aware sub-questions and
  100% screening logs, enforces automated verbatim-anchor and bidirectional
  claim-evidence verification, attributes conflicts by condition/method axis, and
  finalizes contract-complete result.json plus synchronized reports in <=8 steps.
---

# Deep Research & Literature Evidence Synthesis Skill

Use this Skill for multi-step literature review, systematic screening, trend analysis, topic/proposal evaluation, or cross-source evidence synthesis over bounded research files (Markdown, text, JSON/JSONL, CSV/TSV, BibTeX, HTML, or PDFs).

> **Fast-Path Execution Discipline (Target <= 8 Tool Steps)**:
> - Follow the **3-Stage Fast Pipeline** below directly.
> - **Do NOT read `scripts/*.py` source code, `templates/*.json`, or `references/*.md`** during normal runs unless troubleshooting an actual error—every required CLI command and JSON field is specified inline below.
> - **Do NOT write throwaway Python generator scripts** (`build_artifacts.py` / `finalize_result.py`); write `work/evidence_bundle.json` directly and invoke `report_renderer.py --finalize-result` once!

---

## 0. Path & Grounding Rules

1. **Resolve `<SKILL_DIR>` dynamically**: `/skills/weekly-skill` (Harbor container) or `.dsh/skills/deep-research-evidence-synthesis` (local `dsh` sandbox).
2. **Resolve runtime dirs**: `./input`, `./app/work`, `./app/output` when `./input` exists; else `/input`, `/app/work`, `/app/output`. Scripts auto-detect this when flags are omitted.
3. **Strict Anti-Hallucination & Quantitative Cross-Check**:
   - Read actual source text via `work/corpus_digest.txt`; never guess from filenames/labels.
   - Separate **Material Facts** (`material_fact`, verbatim-anchored), **Bounded Inferences** (`bounded_inference`), and **Uncertainties / Gaps** (`gap_origin`).
   - **Comparative & Terminology Fidelity Guard**: Before writing any superlative ("best", "highest", "no data for X"), cross-check **all** included sources for that same material/metric across every condition; preserve exact terminology from verbatim anchors (e.g., never narrow `"< 0.5 ppm toxic gas release"` into `"< 0.5 ppm H2S"` if the source says `"toxic gas"`).
   - **Prospective Protocol Honesty**: Preserve exact candidate queries/constraints verbatim from protocol files and mark unexecuted searches/experiments explicitly as `PROSPECTIVE_NOT_EXECUTED`. Never claim global completeness, global novelty, or completed future experiments.
4. **Anti-Over-Strictness & Hygiene**:
   - Set `status = "completed"` when all deliverables and `output_contract` fields are validly produced from available inputs (record inherent corpus gaps under `uncertainty`/`research_gaps`, never falsely downgrade to `"partial"`). Use `"partial"` only if a required source genuinely failed to parse or a required deliverable could not be completed.
   - Never leak host/temp absolute paths (`C:\Users\...`, `/tmp/...`); always escape `|` inside Markdown tables as `\|` (handled automatically by `report_renderer.py`).

---

## 1. Three-Stage Fast Execution Pipeline

### Stage 1 — Single-Pass Index & Consolidated Digest (1 Command + 1 Read)

Run `corpus_indexer.py` once:

```bash
python "<SKILL_DIR>/scripts/corpus_indexer.py" --input-dir "<INPUT_DIR>" --work-dir "<WORK_DIR>"
```

Then read **only** `<WORK_DIR>/corpus_digest.txt` (it already combines `contract_spec` keys, `case.json` constraints, detected duplicates, `records.csv`, and all primary source files with exact `L1..Ln` line anchors!). Read `<INPUT_DIR>/task.md` only if not already read.

*PDF fallback*: If `corpus_indexer.py` reports `pdf_unavailable` / empty text on a PDF, see [references/error-recovery.md](references/error-recovery.md).

---

### Stage 2 — Write `<WORK_DIR>/evidence_bundle.json` Directly (1 Write)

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
      "title": "<title>",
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
      "locator": "Section 2, L11",
      "verbatim_anchor": "<short exact verbatim phrase copied from corpus_digest.txt>",
      "extracted_finding": "<normalized comparable finding with exact units/conditions>",
      "evidence_type": "material_fact | quantitative_metric | protocol_constraint",
      "strength": "high | medium | low | indirect",
      "applicability_boundary": "<exact temperature, pressure, loading, cohort, or scope>"
    }
  ],
  "claims": [
    {
      "claim_id": "C01",
      "claim_type": "material_fact | bounded_inference",
      "statement": "<specific grounded conclusion>",
      "evidence_ids": ["E01", "E02"],
      "strength": "high | medium | low",
      "boundary": "<explicit scope where C01 holds>"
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
      "applicability_conditions": "<exact regime where side A vs side B holds>"
    }
  ],
  "research_gaps": [
    {
      "gap_id": "G01",
      "gap_origin": "corpus_boundary_gap | methodological_gap | conflicting_evidence_gap | prospective_protocol_unexecuted",
      "description": "<specific gap anchored to source/evidence IDs>",
      "supporting_refs": ["S05", "S07"],
      "bounded_next_step": "<concrete prospective step without claiming completion>"
    }
  ],
  "bounded_proposal": {
    "protocol_status": "PROSPECTIVE_NOT_EXECUTED",
    "summary": "<bounded next-stage screening/verification plan>",
    "candidate_queries": ["<copy verbatim from protocol source if provided>"],
    "constraints": {},
    "validation_plan": []
  },
  "uncertainty": [
    "<explicit corpus boundary, unexecuted protocol, or methodological limitation>"
  ]
}
```

**Checklist while drafting `evidence_bundle.json`**:
- Screen **100% of records in `records.csv` (including duplicates as `excluded` under `EC1`) and 100% of primary source documents** — do **not** add a synthetic `R00` row for `records.csv` itself.
- Keep `evidence_matrix` crisp and high-signal (typically 12–24 exact-anchored rows covering every included study, key multi-arm comparator values, constraints, and exclusion rationale). Never link an `excluded` source's evidence ID to an efficacy claim.
- Use ONLY the canonical section keys above (`sub_questions`, `conflicts`, etc.)—do not duplicate thinner alias keys (`conflict_analysis`, `question_decomposition`) in `evidence_bundle.json`, because `report_renderer.py --finalize-result` maps them automatically onto every `output_contract` key without losing `side_a`/`side_b`/`applicability_conditions`.
- If `contract_spec.json` contains extra custom `output_contract` keys beyond the standard keys above, include those exact keys directly at the top level of `evidence_bundle.json` (or let `report_renderer.py` preserve them cleanly).

---

### Stage 3 — Single-Shot Finalize, Render & Verify (1 Command)

Run `report_renderer.py --finalize-result` once:

```bash
python "<SKILL_DIR>/scripts/report_renderer.py" \
  --bundle "<WORK_DIR>/evidence_bundle.json" \
  --input-dir "<INPUT_DIR>" \
  --work-dir "<WORK_DIR>" \
  --output-dir "<OUTPUT_DIR>" \
  --finalize-result
```

This single command automatically:
1. Synchronizes bidirectional `claims <-> evidence_matrix` links (`link_asymmetry_count == 0`);
2. Computes consistent counts across all outputs;
3. Renders `output/deep_research_report.md` (with all table pipes escaped), `output/evidence_matrix.csv`, and `output/screening_log.csv`;
4. Assembles contract-complete `output/result.json` (preserving every `case.json["output_contract"]` key verbatim without redundant alias duplication or temp-path leaks);
5. Runs `evidence_verifier` in-process and prints the verification metrics.

Inspect the JSON stdout:
- If `ok == true` and `warnings_count == 0` (`contract_coverage == 1.0`, `unscreened_sources_count == 0`, `unmatched_quote == 0`, `link_asymmetry_count == 0`): **you are done—finish immediately!**
- If any warning appears (`unmatched_quote` or `missing_contract_keys`), fix only that field in `work/evidence_bundle.json` and re-run the single `--finalize-result` command **at most once**.

---

## 2. Bundled Resources (On-Demand Reference Only)

- **Runtime requirement**: Python 3.10+ standard library only (zero mandatory third-party packages; optional PDF extractors `pdftotext` / `fitz` / `pypdf` auto-detected).
- **Scripts**: [scripts/corpus_indexer.py](scripts/corpus_indexer.py), [scripts/report_renderer.py](scripts/report_renderer.py), [scripts/evidence_verifier.py](scripts/evidence_verifier.py).
- **Detailed references (read only if needed)**: [references/pipeline-schemas.md](references/pipeline-schemas.md), [references/conflict-and-gap-rubric.md](references/conflict-and-gap-rubric.md), [references/error-recovery.md](references/error-recovery.md).
- **Templates & Example**: [templates/research_plan_template.json](templates/research_plan_template.json), [templates/evidence_bundle_template.json](templates/evidence_bundle_template.json), [examples/minimal_example.md](examples/minimal_example.md).
