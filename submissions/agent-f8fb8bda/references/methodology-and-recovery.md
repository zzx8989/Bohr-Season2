# Methodology, Schemas, Conflict/Gap Rubric & Error Recovery Reference

> **On-Demand Reference**: Standard execution commands and schemas are inline in [SKILL.md](../SKILL.md). Consult this file only when designing custom extensions, debugging edge cases, or auditing rubric alignment.

---

## 1. Epistemic Layering & Anti-Overclaim Contract

Every statement in the synthesis belongs to one of three explicit epistemic tiers:

1. **Material Fact (`material_fact`)**: Directly stated or quantitatively measured in a provided source document. Must link to `evidence_id` with exact `source_id`, `file_path`, `locator` (`Page P, Section S, Lx-Ly`), and `verbatim_anchor`, and every measured number must pass `C04_numeric_provenance`.
2. **Bounded Inference (`bounded_inference`)**: Cross-source comparison, trade-off synthesis, or mechanistic reconciliation derived strictly from `>= 2` verified `evidence_id` entries. Must state an explicit `boundary` (operating regime, temperature, pressure, cohort, or dataset scope).
3. **Uncertainty / Grounded Gap (`gap_origin`)**: Explicit limitation, missing control, conflicting regime, unreadable file, or unexecuted protocol.

**Forbidden Overclaims**:
- Never write `"globally complete"`, `"exhaustive global search"`, `"first ever in the world"`, `"proves global novelty"`, or `"experiments confirm our proposal"` unless quoting a source verbatim with attribution (`"Source SXX claims..."`).
- Anchor scope language explicitly: *"Within the N provided primary sources (M records)..."*.

---

## 2. Conflict Attribution Protocol (Anti-Handwave)

When two or more sources report diverging rankings, effect sizes, or mechanisms:

1. **Never take one side silently** and **never write bare hand-waving** (`"remains controversial"`, `"mixed results"`, `"尚存争议"`) without exact condition bounds.
2. **Anchor both sides** with explicit `evidence_id` + `source_id` + exact quantitative/qualitative values (`side_a`, `side_b`).
3. **Classify `conflict_axis`** (choose primary axis):
   - `experimental_condition` (temperature, stack pressure, loading, concentration, dosage, environment)
   - `dataset_or_population` (cohort, benchmark split, material system, organism)
   - `metric_definition` (retention vs impedance, AUC vs F1, normalized vs raw)
   - `method_assumption` (protocol, model/basis, measurement technique, statistical test)
   - `timeframe` (cycle count, follow-up duration, publication era)
4. **Compare evidence strength** (`strength_comparison`: direct vs indirect, matched controls, sample size, reproducibility).
5. **State `resolution` & `applicability_conditions`**:
   - `reconciled_by_condition`: both findings hold in distinct regimes (state exact boundary).
   - `unresolved_with_boundary`: genuine contradiction within overlapping regimes (report both sides with uncertainty and register a `conflicting_evidence_gap`).

---

## 3. Gap Origin Taxonomy

Every `research_gaps` entry must carry one of four `gap_origin` values plus `supporting_refs`:

| `gap_origin` | Meaning | Required Anchor |
|---|---|---|
| `corpus_boundary_gap` | Absent from all N provided sources (distinct from claiming "never studied globally") | Screened source IDs or zero-hit `search_log.json` query |
| `methodological_gap` | Provided sources lack controls, ablations, uncertainty intervals, or standardized metrics | Specific `SXX` / `EXX` IDs |
| `conflicting_evidence_gap` | Provided sources disagree under overlapping conditions and require targeted arbitration | `CFXX` conflict ID |
| `prospective_protocol_unexecuted` | Planned search, screening, or validation protocol defined in input constraints/sources but not executed | Protocol source ID (`SXX`) + `PROSPECTIVE_NOT_EXECUTED` |

---

## 4. Harbor `output/result.json` Mapping & Status Separation

1. **Mandatory Base Fields**: `case_id`, `status`, `parse_status`, `sources`, `uncertainty`, `change_records`, `counts`, `verification`.
2. **Separated Status Semantics**:
   - `parse_status` (`ok` / `partial` / `failed`): set deterministically by `corpus_indexer.py` from actual primary source extraction results.
   - `case_status` inside `verification` (`complete` / `complete_with_warnings` / `partial` / `incomplete` / `failed`): set deterministically by `evidence_verifier.py` across all 10 checks (`C01`–`C10`).
   - `result.json["status"]`: stays `"completed"` when all `output_contract` fields and deliverables are validly produced from readable sources (inherent corpus gaps go into `research_gaps` and `uncertainty`, NOT a false `"partial"` downgrade).
3. **Dynamic `output_contract` Adaptation**:
   - `report_renderer.py --finalize-result` preserves every top-level key declared in `case.json["output_contract"]` verbatim with type-matched values and zero redundant alias duplication.
   - If `output_contract` expects custom deliverable filenames (e.g., `synthesis_report.md`, `evidence_table.csv`, `prisma_flow.svg`), `report_renderer.py` syncs them automatically—and pairs every `.svg` with a rendered `.png` preview so no orphaned diagram is ever emitted.

---

## 5. Edge-Case & Error Recovery Playbook

1. **PDF Extraction & Scanned PDFs**:
   - `corpus_indexer.py` executes `pdftotext -layout` -> `pdfplumber` tables -> `fitz` -> `pdfplumber` -> `pypdf` -> `PyPDF2` -> automatic `pdftoppm + tesseract` OCR cascade (logging retries to `work/tool_ledger.jsonl`).
   - If all extractors and OCR return empty (`pdf_unavailable`), **never fabricate content**; record `"decision": "uncertain"`, `"reason": "unreadable_pdf_extraction_failed"`, add to `uncertainty`, and set `status = "partial"` only if the unreadable PDF is essential to answering the core research question.
2. **Large Multi-Page PDF Corpora (`digest_mode == "tiered"`)**:
   - When non-metadata text exceeds 45,000 chars, `corpus_indexer.py` automatically outputs a compact metadata/outline/abstract digest instead of truncating blindly.
   - Run `corpus_query.py --plan work/research_plan.json --top-k 6` (pure-stdlib BM25 + regex + numeric matcher) to retrieve cross-subquestion deduplicated page/line windows with marginal-gain stopping recommendations.
3. **Multi-Format Office & Bibliographic Files**:
   - `.docx`, `.xlsx`, `.pptx` are parsed via pure-stdlib `zipfile` + `xml.etree.ElementTree` (including tables and sheets) without requiring `python-docx` or `openpyxl`.
   - `.ris`, `.nbib`, `.enw`, `.bib`, `.csv`, `.tsv`, `.json`, `.jsonl` are parsed into normalized bibliographic records for SHA-256 / DOI / normalized-title deduplication.
4. **Zero-Hit Sub-Questions**:
   - Broaden query synonyms once in `corpus_query.py`; if still zero hits, record an explicit `corpus_boundary_gap` citing the exact tested queries and keep `status = "completed"`.
5. **Missing or Malformed `case.json`**:
   - Fall back to `input/task.md` and all non-metadata files under `input/`, log the issue in `uncertainty`, and still deliver full `result.json`, `deep_research_report.md`, `evidence_matrix.csv`, and `screening_log.csv`.
6. **External Network / Rate-Limit Boundaries**:
   - This Skill operates offline-first over bounded `/input/` materials with zero external API keys. When inputs specify prospective web/database search strings, preserve them verbatim under `bounded_proposal` with `protocol_status = "PROSPECTIVE_NOT_EXECUTED"` rather than fabricating live search results.
