# Conflict Attribution, Evidence Strength & Bounded Claim Rubric

Use these rules during Stage 3 so conclusions remain strictly verifiable, nuanced, and free of unsupported extrapolation.

---

## 1. Three-Tier Epistemic Separation (Mandatory)

Every major statement in `claims`, `deep_research_report.md`, and `result.json` MUST fall into one of three explicit tiers:

| Tier | Tag | Definition | Rule |
|---|---|---|---|
| **Material Fact** | `material_fact` | Direct measurement, protocol rule, citation, or explicit quote found verbatim in an input source. | Must cite exact `source_id`, `file_path`, `locator`, and `verbatim_anchor`. |
| **Bounded Inference** | `bounded_inference` | Cross-source comparison, trend synthesis, or feasibility implication derived strictly by combining >=2 material facts. | Must cite all supporting `evidence_ids` and state the explicit condition/boundary under which the inference holds. |
| **Uncertainty / Gap** | `uncertainty` / `research_gaps` | Anything absent from the provided sources, contradicted without decisive evidence, or belonging to a prospective unexecuted protocol. | Never extrapolate as fact; classify with `gap_origin` and state what prospective evidence would resolve it. |

---

## 2. Evidence Strength Grading

Assign `strength` to each entry in `evidence_matrix`:
- **`high`**: Direct empirical data, explicit protocol/contract table, or replicated quantitative result within the exact target domain and condition.
- **`medium`**: Single-study result, limited sample size, or closely analogous condition requiring minor boundary qualification.
- **`low`**: Secondary mention, preliminary/pilot observation, incomplete reporting (missing baseline/sample size), or high methodological bias.
- **`indirect`**: Background or adjacent-domain evidence that informs framing but does not directly test the research question.

---

## 3. Structured Conflict Attribution Protocol

Whenever two or more sources report diverging numbers, directions, or recommendations:

1. **Never choose one side silently** and **never summarize as "remains debated" without attribution**.
2. Classify the primary **`conflict_axis`**:
   - `dataset_or_population`: Different cohorts, materials, species, or benchmarks.
   - `experimental_condition`: Different temperatures, doses, hardware, prompts, or budgets.
   - `metric_definition`: Different evaluation formulas, thresholds, or endpoints.
   - `method_assumption`: Different baselines, controls, or statistical models.
   - `timeframe`: Earlier vs later findings reflecting protocol or technology shifts.
3. Compare **evidence strength** transparently (sample size, control rigor, directness, reproducibility).
4. Record **`resolution`**:
   - `reconciled_by_condition`: Both findings are consistent once stratified by condition/axis (state the exact boundary).
   - `unresolved_with_boundary`: Genuine empirical contradiction persists within overlapping conditions; report both sides with uncertainty and register a corresponding `conflicting_evidence_gap`.

---

## 4. Gap Origin Classification & Anti-Overclaim Guardrails

Every item in `research_gaps` MUST specify one of four origins:
- `corpus_boundary_gap`: Not reported in any of the N provided sources (explicitly distinct from claiming "never studied globally").
- `methodological_gap`: Provided sources lack controls, standardized metrics, ablation, or uncertainty intervals needed to decide.
- `conflicting_evidence_gap`: Provided sources disagree on overlapping conditions and require targeted arbitration.
- `prospective_protocol_unexecuted`: Specified as a planned search/screening/experimental protocol in the input materials that has not yet been executed.

**Forbidden Overclaims**:
- Never write "globally complete", "exhaustive literature search across all published work", "first ever / globally novel", or "experiments confirm" unless literally stated inside a quoted source (and even then attribute it as "Source SXX claims...").
- Always anchor scope language: e.g., *"Within the 9 provided sources (10 records)..."*.
