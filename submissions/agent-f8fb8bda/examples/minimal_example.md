# Minimal Illustrative Example (示例 — Illustrative Only)

> **Notice**: Everything in this document is a **synthetic illustrative walkthrough** demonstrating interfaces, CLI commands, and output schemas. It is **not** an official contest test case, prepared answer, or benchmark score.

---

## 1. Illustrative Input Layout

```text
/input/
├── case.json
├── task.md
├── records.csv
└── sources/
    ├── S01_electrolyte_rt.pdf       # Multi-page PDF with room-temperature table
    ├── S02_electrolyte_low_t.md     # Low-temperature study (conflicting ranking)
    └── S03_unrelated_cathode.docx   # Out-of-scope cathode synthesis note
```

Illustrative `/input/case.json` excerpt:

```json
{
  "case_id": "illustrative-demo-01",
  "research_question": "Compare electrolyte A vs B on ionic conductivity at 25 C and -20 C within the provided corpus.",
  "output_contract": {
    "research_synthesis": {},
    "question_decomposition": [],
    "screening_summary": {},
    "evidence_matrix": [],
    "conflict_analysis": [],
    "research_gaps": []
  }
}
```

---

## 2. Step-by-Step Invocation

```bash
# Stage 1: Single-pass multi-format index & contract extraction
python "<SKILL_DIR>/scripts/corpus_indexer.py" --input-dir /input --work-dir /app/work

# Stage 2 (ONLY when digest_mode == "tiered" on large PDF corpora):
# Batch-execute DAG sub-question queries with cross-SQ deduplication
python "<SKILL_DIR>/scripts/corpus_query.py" \
  --work-dir /app/work \
  --plan /app/work/research_plan.json \
  --top-k 6

# Stage 3: Agent writes /app/work/evidence_bundle.json directly from grounded anchors

# Stage 4: Single-shot sync, PRISMA reconciliation, render report/CSV, finalize result.json & 10-check verify
python "<SKILL_DIR>/scripts/report_renderer.py" \
  --bundle /app/work/evidence_bundle.json \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output \
  --finalize-result
```

---

## 3. Illustrative Output Excerpt (示例输出)

Illustrative `/app/output/result.json` (abbreviated):

```json
{
  "case_id": "illustrative-demo-01",
  "status": "completed",
  "parse_status": "ok",
  "sources": [
    {"source_id": "S01", "file_path": "sources/S01_electrolyte_rt.pdf", "extraction_method": "pdftotext+pdfplumber_tables", "ingestion_ok": true, "page_count": 4, "decision": "included"},
    {"source_id": "S02", "file_path": "sources/S02_electrolyte_low_t.md", "extraction_method": "utf8_text", "ingestion_ok": true, "page_count": null, "decision": "included"},
    {"source_id": "S03", "file_path": "sources/S03_unrelated_cathode.docx", "extraction_method": "docx_xml", "ingestion_ok": true, "page_count": null, "decision": "excluded"}
  ],
  "research_synthesis": {
    "title": "Illustrative Bounded Synthesis: Electrolyte A vs B",
    "scope_statement": "Bounded strictly to the 3 provided input sources; neither global completeness nor completed experiments are claimed.",
    "claims": [
      {
        "claim_id": "C01",
        "claim_type": "bounded_inference",
        "statement": "Electrolyte A reaches 11.2 mS/cm vs 8.7 mS/cm for B at 25 C (E01), whereas B retains higher conductivity at -20 C (E02).",
        "evidence_ids": ["E01", "E02"],
        "boundary": "Applies only to the tested 25 C and -20 C regimes in S01-S02."
      }
    ]
  },
  "question_decomposition": [
    {"sub_question_id": "SQ1", "question": "Screen provided sources against domain criteria", "depends_on": [], "wave": "wave_1_prerequisite"},
    {"sub_question_id": "SQ2", "question": "Compare conductivity of A vs B across 25 C and -20 C", "depends_on": ["SQ1"], "wave": "wave_2_parallel"}
  ],
  "screening_summary": {
    "total_records_screened": 3,
    "included": 2,
    "excluded": 1,
    "uncertain": 0,
    "duplicates_excluded": 0,
    "prisma_reconciled": true
  },
  "evidence_matrix": [
    {
      "evidence_id": "E01",
      "sub_question_id": "SQ2",
      "claim_ids": ["C01"],
      "source_id": "S01",
      "file_path": "sources/S01_electrolyte_rt.pdf",
      "locator": "Page 2, Section 2, L38-L40",
      "verbatim_anchor": "Electrolyte A reached 11.2 mS/cm vs 8.7 mS/cm for B at 25 C",
      "extracted_finding": "At 25 C, Electrolyte A (11.2 mS/cm) exceeds Electrolyte B (8.7 mS/cm).",
      "strength": "high",
      "applicability_boundary": "25 C coin-cell EIS measurement"
    }
  ],
  "conflict_analysis": [
    {
      "conflict_id": "CF01",
      "conflict_axis": "experimental_condition",
      "side_a": "E01 (S01): A > B at 25 C (11.2 vs 8.7 mS/cm)",
      "side_b": "E02 (S02): B > A at -20 C",
      "resolution": "reconciled_by_condition",
      "applicability_conditions": "Ranking reverses across operating temperature (25 C vs -20 C)."
    }
  ],
  "research_gaps": [
    {
      "gap_id": "G01",
      "gap_origin": "corpus_boundary_gap",
      "description": "No long-term cycling (>500 cycles) is reported in S01-S03.",
      "supporting_refs": ["S01", "S02"],
      "bounded_next_step": "Define a prospective cycling-stability screening query under matched temperature."
    }
  ],
  "uncertainty": [
    "No intermediate temperature points between -20 C and 25 C appear in the provided corpus."
  ],
  "verification": {
    "ok": true,
    "parse_status": "ok",
    "case_status": "complete",
    "checks_passed": 10,
    "checks_total": 10,
    "warnings_count": 0
  }
}
```
