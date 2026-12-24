# Minimal Illustrative Example (示例 — Illustrative Only)

> **Notice**: Everything in this document is a **synthetic illustrative walkthrough** demonstrating interfaces, CLI commands, and output formats. It is **not** an official contest test case, prepared answer, or benchmark score.

---

## 1. Illustrative Input Layout

```text
/input/
├── case.json
├── task.md
└── sources/
    ├── S01_electrolyte_rt.md       # Room-temperature ionic conductivity study
    ├── S02_electrolyte_low_t.md    # Low-temperature conductivity study (conflicting ranking)
    └── S03_unrelated_cathode.md    # Out-of-scope cathode synthesis note
```

Illustrative `/input/case.json` excerpt:

```json
{
  "case_id": "illustrative-demo-01",
  "research_question": "Compare electrolyte A vs B on ionic conductivity and low-temperature retention within the provided corpus.",
  "output_contract": {
    "research_synthesis": {},
    "evidence_matrix": [],
    "screening_summary": {},
    "conflicts": [],
    "research_gaps": []
  }
}
```

---

## 2. Step-by-Step Invocation

```bash
# Stage 1: Single-pass corpus & contract indexing
python "<SKILL_DIR>/scripts/corpus_indexer.py" --input-dir /input --work-dir /app/work

# Stages 2–3: Agent reads /app/work/contract_spec.json, /app/work/corpus_manifest.json,
# and /app/work/extracted_text/*.numbered.txt, then writes:
#   /app/work/research_plan.json
#   /app/work/evidence_bundle.json

# Stage 4: Render synchronized report and CSV matrices + write /app/output/result.json
python "<SKILL_DIR>/scripts/report_renderer.py" \
  --bundle /app/work/evidence_bundle.json \
  --work-dir /app/work \
  --output-dir /app/output

# Stage 5: Non-blocking deterministic grounding & contract verification
python "<SKILL_DIR>/scripts/evidence_verifier.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output \
  --bundle /app/work/evidence_bundle.json
```

---

## 3. Illustrative Output Excerpt (示例输出)

Illustrative `/app/output/result.json` (abbreviated):

```json
{
  "case_id": "illustrative-demo-01",
  "status": "completed",
  "sources": [
    {"source_id": "S01", "file_path": "sources/S01_electrolyte_rt.md", "decision": "included"},
    {"source_id": "S02", "file_path": "sources/S02_electrolyte_low_t.md", "decision": "included"},
    {"source_id": "S03", "file_path": "sources/S03_unrelated_cathode.md", "decision": "excluded"}
  ],
  "research_synthesis": {
    "scope_statement": "Bounded strictly to the 3 provided input sources; no global literature completeness claimed.",
    "claims": [
      {
        "claim_id": "C01",
        "claim_type": "bounded_inference",
        "statement": "Electrolyte A outperforms B at 25 C (E01), whereas B retains higher conductivity at -20 C (E02).",
        "evidence_ids": ["E01", "E02"],
        "boundary": "Applies only to the tested temperature regimes (25 C vs -20 C) in S01–S02."
      }
    ]
  },
  "evidence_matrix": [
    {
      "evidence_id": "E01",
      "sub_question_id": "SQ1",
      "claim_ids": ["C01"],
      "source_id": "S01",
      "file_path": "sources/S01_electrolyte_rt.md",
      "locator": "Section 2, L8-L10",
      "verbatim_anchor": "Electrolyte A reached 11.2 mS/cm vs 8.7 mS/cm for B at 25 C",
      "extracted_finding": "At 25 C, Electrolyte A (11.2 mS/cm) > Electrolyte B (8.7 mS/cm).",
      "strength": "high",
      "applicability_boundary": "25 C coin-cell impedance test"
    }
  ],
  "screening_summary": {"total": 3, "included": 2, "excluded": 1, "uncertain": 0},
  "conflicts": [
    {
      "conflict_id": "CF01",
      "conflict_axis": "experimental_condition",
      "side_a": "E01 (S01): A > B at 25 C",
      "side_b": "E02 (S02): B > A at -20 C",
      "resolution": "reconciled_by_condition",
      "applicability_conditions": "Ranking reverses across operating temperature (25 C vs -20 C)."
    }
  ],
  "research_gaps": [
    {
      "gap_id": "G01",
      "gap_origin": "corpus_boundary_gap",
      "description": "No long-term cycling stability (>500 cycles) is reported in S01–S03.",
      "supporting_refs": ["S01", "S02"],
      "bounded_next_step": "Add prospective cycling-retention search or testing under matched temperature."
    }
  ],
  "uncertainty": [
    "No intermediate temperature points between -20 C and 25 C are present in the provided corpus."
  ],
  "change_records": [
    {"step_id": "T01", "action": "Indexed 3 input sources and parsed case.json contract", "artifact": "work/corpus_manifest.json"},
    {"step_id": "T-RENDER", "action": "Rendered deep_research_report.md, evidence_matrix.csv, screening_log.csv", "artifact": "output/deep_research_report.md"},
    {"step_id": "T-VERIFY", "action": "Verified 100% quote grounding and output_contract coverage", "artifact": "work/verification_report.json"}
  ]
}
```
