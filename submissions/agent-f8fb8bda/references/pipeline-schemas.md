# Pipeline Schemas & Harbor `result.json` Contract Mapping

All intermediate work artifacts live in `<WORK_DIR>` (e.g., `/app/work` or `./app/work`), and all final deliverables live in `<OUTPUT_DIR>` (e.g., `/app/output` or `./app/output`).

---

## 1. `research_plan.json` (Stage 2)

```json
{
  "case_id": "<exact case_id from input/case.json>",
  "research_question": "<primary question restated accurately without scope inflation>",
  "scope_bounds": {
    "corpus_sources_count": 9,
    "structured_records_count": 10,
    "time_or_domain_bounds": "<explicit scope from case.json / sources>",
    "out_of_scope_statements": ["No global literature completeness claimed", "No unexecuted experiments claimed"]
  },
  "sub_questions": [
    {
      "sub_question_id": "SQ1",
      "question": "<atomic verifiable sub-question>",
      "dimension": "mechanism | method | benchmark | constraint | trend",
      "evidence_requirement": "<what exact metric or statement answers SQ1>",
      "depends_on": [],
      "wave": "wave_1_prerequisite",
      "stopping_criterion": "<when enough evidence within the bounded corpus is gathered>"
    }
  ],
  "screening_protocol": {
    "inclusion_criteria": ["IC1: ...", "IC2: ..."],
    "exclusion_criteria": ["EC1: ...", "EC2: ..."],
    "deduplication_rule": "Exact SHA-256 hash, DOI match, then normalized title match"
  }
}
```

---

## 2. `evidence_bundle.json` (Stage 3 — Input to `report_renderer.py` & `evidence_verifier.py`)

```json
{
  "case_id": "<exact case_id>",
  "title": "<concise grounded title>",
  "status": "completed",
  "scope_statement": "Grounded strictly in the N provided sources / M records under input/; neither global completeness nor unexecuted experimental outcomes are claimed.",
  "executive_summary": "<2-4 concise sentences separating material facts, bounded inferences, and key gaps>",
  "sub_questions": [],
  "screening_log": [
    {
      "record_id": "R01",
      "source_id": "S01",
      "file_path": "sources/paper_01.md",
      "title": "<source title>",
      "decision": "included | excluded | uncertain",
      "criteria_matched": ["IC1", "IC2"],
      "reason": "<concrete criterion-linked rationale>",
      "notes": ""
    }
  ],
  "evidence_matrix": [
    {
      "evidence_id": "E01",
      "sub_question_id": "SQ1",
      "claim_ids": ["C01"],
      "source_id": "S01",
      "file_path": "sources/paper_01.md",
      "locator": "Section 3.2, L42-L46",
      "verbatim_anchor": "<short verbatim phrase or exact number from numbered snapshot>",
      "extracted_finding": "<normalized comparable finding>",
      "evidence_type": "material_fact | quantitative_metric | protocol_constraint",
      "strength": "high | medium | low | indirect",
      "applicability_boundary": "<exact condition, sample size, system, or timeframe>"
    }
  ],
  "claims": [
    {
      "claim_id": "C01",
      "claim_type": "material_fact | bounded_inference",
      "statement": "<specific bounded claim>",
      "evidence_ids": ["E01", "E02"],
      "strength": "high | medium | low",
      "boundary": "<explicit scope where C01 holds>"
    }
  ],
  "conflicts": [
    {
      "conflict_id": "CF01",
      "conflict_axis": "dataset_or_population | experimental_condition | metric_definition | method_assumption | timeframe",
      "side_a": "E01 (S01): <exact finding and condition>",
      "side_b": "E04 (S04): <exact finding and condition>",
      "strength_comparison": "<which side has stronger direct evidence and why>",
      "resolution": "reconciled_by_condition | unresolved_with_boundary",
      "applicability_conditions": "<when side A vs side B applies>"
    }
  ],
  "research_gaps": [
    {
      "gap_id": "G01",
      "gap_origin": "corpus_boundary_gap | methodological_gap | conflicting_evidence_gap | prospective_protocol_unexecuted",
      "description": "<specific gap anchored to screening/evidence IDs>",
      "supporting_refs": ["S03", "CF01"],
      "bounded_next_step": "<concrete prospective verification step without claiming it is completed>"
    }
  ],
  "uncertainty": [
    "<explicit limitation, unverified parameter, or corpus boundary>"
  ]
}
```

---

## 3. Harbor `output/result.json` Mapping Contract

1. **Mandatory Harbor Base Fields**:
   - `case_id`: exact string from `input/case.json`
   - `status`: `"completed"` (or `"partial"` strictly when a required source/deliverable failed)
   - `sources`: list of all indexed non-metadata source objects (`source_id`, `file_path`, `decision`, `extraction_method`)
   - `uncertainty`: list of explicit uncertainties, biases, conflicts, and scope boundaries
   - `change_records`: concise ordered list of pipeline steps/updates (`step_id`, `action`, `artifact`)
2. **Exact `output_contract` Preservation**:
   - Read `work/contract_spec.json -> output_contract_keys`.
   - Every single key listed in `case.json["output_contract"]` MUST appear at the top level of `output/result.json` with a grounded, type-compatible value.
   - Example mapping when `output_contract` expects domain-specific keys:
     - If `output_contract` specifies `synthesis_summary` (string) → populate with bounded synthesis text.
     - If `output_contract` specifies `evidence_count` or custom numeric counters → populate with exact integer matching `evidence_matrix`.
     - If `output_contract` specifies a file path field (e.g., `report_path`, `matrix_csv`) → populate with the exact relative path under `/app/output/` and verify that file exists.
     - If `output_contract` includes extra/unmapped metadata keys (e.g., from contract-variant tests) → preserve every key with an honest, type-matched value (`0`, `{}`, `[]`, or grounded string) instead of dropping it or failing.
