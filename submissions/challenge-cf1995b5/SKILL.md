---
name: experimental-plan-design-and-refinement
description: >-
  Source-grounded experimental plan generation, constraint-aware multi-version
  refinement, and deterministic verification skill for Harbor scientific tasks.
  Indexes scientific sources and prospective resource/price/booking contracts
  into one line-numbered digest, builds 3 versioned candidate plans with
  confounder-matched controls and finite parameter domains, runs deterministic
  Python arithmetic, DAG critical-path and booking-conflict checks plus
  domain-specialized checks (wet-lab microplate geometry, materials yield and
  non-destructive-first ordering, numerical simulation compute/convergence
  audits), and finalizes contract-complete deliverables in <=10 steps.
---

# Experimental Plan Generation & Refinement Skill

Use this Skill to turn bounded research goals, scientific sources, and explicit resource/price/booking constraints into execution-ready, peer-reviewable, and version-controlled experimental plans across **wet-lab biology**, **materials synthesis & characterization**, **numerical simulation**, or general scientific workflows.

> **Fast-Path Execution Discipline (Target <= 5–7 Tool Steps)**:
> - Follow the **3-Stage Pipeline** below directly.
> - **Do NOT read `scripts/*.py`, `templates/*`, `references/*.md`, `work/contract_spec.json`, or individual `input/sources/*` files** during normal runs—Stage 1 `plan_context_digest.txt` already contains every input file with `L1..Ln` anchors and all `output_contract` keys in one read.
> - **Do NOT write ad-hoc Python calculator scripts or run post-build shell verification loops** (`Get-ChildItem`/`grep`/`Get-Content`); `plan_verifier_and_builder.py` already prints `contract_coverage`, `host_path_clean`, and `result_json_valid` in its JSON summary. Once Stage 3 succeeds with no fixable warnings, return your concise final answer immediately!

---

## 0. Path, Grounding & Honesty Guardrails

1. **Resolve `<SKILL_DIR>` dynamically**: `/skills/weekly-skill` (Harbor container) or `.dsh/skills/experimental-plan-design-and-refinement` (local `dsh` sandbox).
2. **Resolve runtime directories**: `./input`, `./app/work`, `./app/output` when `./input` exists; else `/input`, `/app/work`, `/app/output`. Scripts auto-detect these paths when flags are omitted.
3. **Strict Source Grounding & Epistemic Honesty**:
   - Read actual source and contract text from `work/plan_context_digest.txt`; never guess parameters, prices, or equipment specs from filenames or domain labels.
   - Explicitly declare in `epistemic_scope` that organizer resource/price/booking contracts are **prospective planning scenarios**, NOT verified live lab inventories, official vendor quotes, EHS/IRB safety approvals, or measured future experimental responses.
   - Never fabricate missing prices, equipment ranges, or literature values—mark missing items as `null` / `UNSPECIFIED_IN_CONTRACT` and record them under `uncertainty`.
   - Separate **execution steps** from **mandatory pre-execution confirmations** (`safety`, `ethics`, `equipment_availability`, `expert_review`)—never present unapproved safety/ethics assumptions as executable fact.
4. **Anti-Over-Strictness & Status Policy**:
   - Set `status = "completed"` whenever all required deliverables and `output_contract` fields are validly produced from available inputs (even when inputs contain missing optional specs or infeasible budget/schedule conflicts—diagnose conflicts quantitatively and provide a feasible revised plan or explicit infeasibility explanation under `uncertainty`). Use `"partial"` only if a mandatory primary source genuinely failed to parse and could not be recovered.
   - Never leak host/temp absolute paths (`C:\Users\...`, `/tmp/...`).

---

## 1. Three-Stage Fast Execution Pipeline

### Stage 1 — Single-Pass Context & Contract Indexing (1 Command + 1 Read)

Run `context_indexer.py` once:

```bash
python "<SKILL_DIR>/scripts/context_indexer.py" --input-dir "<INPUT_DIR>" --work-dir "<WORK_DIR>"
```

Then read **only** `<WORK_DIR>/plan_context_digest.txt` (it consolidates `case.json`, `output_contract` keys, all scientific sources with `L1..Ln` line anchors, and all prospective resource/price/booking/domain contracts). Read `<INPUT_DIR>/task.md` only if not already read.

*PDF fallback*: If `context_indexer.py` flags `pdf_issues` (`pdf_empty_text_needs_ocr` or `pdf_unavailable`), consult [references/error-recovery.md](references/error-recovery.md).

---

### Stage 2 — Write `<WORK_DIR>/plan_bundle.json` Directly (1 Write)

Write ONE structured JSON object to `<WORK_DIR>/plan_bundle.json` covering all **6 core elements** (hypotheses & variables, controls, equipment & materials, time & cost, finite parameter domains, risks & contingencies), **3 versioned candidate plans** (e.g., `P1 (v1)` full baseline, `P2 (v2)` primary constraint/budget/booking-revised feasible plan, `P3 (v3)` fallback/de-risked or minimal-viable alternative—adapted to the exact scenarios in `case.json`), and **4 confirmation categories**:

```json
{
  "case_id": "<exact case_id from plan_context_digest.txt>",
  "title": "<concise grounded plan title>",
  "domain_profile": "wet_lab | materials_synthesis | numerical_simulation | general",
  "status": "completed",
  "recommended_plan_id": "P2",
  "default_budget_cap": 5000,
  "default_currency": "USD",
  "default_time_budget_min": 480,
  "epistemic_scope": "Prospective experimental planning output grounded strictly in the provided scientific sources and organizer resource/price/booking contracts; not claimed as live lab inventory, official vendor quotes, EHS/IRB safety approvals, or measured future responses.",
  "executive_summary": "<3-5 crisp sentences summarizing goal, chosen plan, verified cost/time, key revision trade-offs, and blocking confirmations>",
  "hypotheses": [
    {
      "hypothesis_id": "H1",
      "statement": "<falsifiable hypothesis linking IV to DV>",
      "primary_readout": "<measurable metric + unit>",
      "decision_criterion": "<quantitative pass/fail threshold or statistical rule>",
      "evidence_ids": ["EV01"]
    }
  ],
  "variables": [
    {
      "var_id": "V1",
      "name": "annealing_temp_c",
      "role": "independent | dependent | controlled | confounder",
      "operational_definition": "<how set or measured>",
      "unit": "C",
      "domain": {"allowed_values": [350, 450, 550]},
      "mitigation": "<required if role=confounder and not covered by a control>",
      "source_basis": "EV01 (file L12)"
    }
  ],
  "controls": [
    {
      "control_id": "CTRL1",
      "control_type": "blank | negative_vehicle | positive | dose_gradient | reference_benchmark",
      "setup": "<exact composition/condition>",
      "confounders_mitigated": ["V4", "<confounder name>"],
      "validity_criterion": "<quantitative acceptance range for valid run>"
    }
  ],
  "equipment_and_materials": [
    {
      "equipment_id": "EQ1",
      "category": "instrument | consumable | reagent | compute_cluster",
      "model_or_spec": "<exact model, grade, purity, or hardware spec from input>",
      "exclusive": true,
      "operating_ranges": {"annealing_temp_c": {"min": 100, "max": 900}},
      "available_windows": [{"start_min": 0, "end_min": 480}],
      "max_booking_hours": 6.0,
      "substitutability": "non_substitutable | substitutable_with_requalification | interchangeable",
      "alternatives": ["<specific alternative or none>"],
      "source_basis": "EV02"
    }
  ],
  "candidate_plans": [
    {
      "plan_id": "P1",
      "version": "v1",
      "label": "Full Baseline Plan",
      "scenario_trigger": "Unconstrained / initial research scope",
      "change_reason": "Initial baseline before constraint tightening",
      "inference_scope_impact": "Full statistical power and full factor-interaction coverage",
      "budget_cap": 5000,
      "time_budget_min": 480,
      "sample_design": {
        "arms": [
          {"name": "treatment_grid", "arm_type": "treatment", "levels": 6, "biological_replicates": 3, "technical_replicates": 2, "timepoints": 1},
          {"name": "controls", "arm_type": "control", "levels": 2, "biological_replicates": 3, "technical_replicates": 2, "timepoints": 1}
        ],
        "claimed_total_samples": 48
      },
      "steps": [
        {
          "step_id": "S01",
          "action": "<specific executable action>",
          "depends_on": [],
          "equipment_id": "EQ1",
          "duration_min": 90,
          "scheduled_start_min": 0,
          "scheduled_end_min": 90,
          "destructive": false,
          "sample_batch_id": "B1",
          "sample_mass_required_mg": 15,
          "parameters": [
            {"name": "annealing_temp_c", "value": 450, "unit": "C", "domain": {"allowed_values": [350, 450, 550]}}
          ],
          "acceptance_criterion": "<in-process QC threshold>"
        }
      ],
      "cost_items": [
        {"item_id": "C01", "name": "Furnace booking", "category": "equipment", "unit_price": 120, "quantity_minutes": 90, "unit": "hr", "pricing_basis": "organizer_prospective_contract"}
      ],
      "domain_specific": {}
    }
  ],
  "risks_and_contingencies": [
    {
      "risk_id": "R01",
      "failure_mode": "<specific failure mode: contamination, no signal, yield deficit, divergence, etc.>",
      "detection_criterion": "<quantitative early warning metric>",
      "stop_loss_point": "<exact Go/No-Go abort threshold>",
      "fallback_path": "<concrete alternative protocol or parameter shift>",
      "linked_steps": ["S01"]
    }
  ],
  "confirmation_checklist": [
    {"confirm_id": "CF01", "category": "safety", "item": "<EHS/chemical/biosafety approval>", "owner": "EHS / Lab Safety Officer", "blocking": true},
    {"confirm_id": "CF02", "category": "ethics", "item": "<IRB/IACUC/dual-use check or explicit N/A sign-off>", "owner": "PI / Ethics Committee", "blocking": true},
    {"confirm_id": "CF03", "category": "equipment_availability", "item": "<live booking & calibration verification>", "owner": "Facility Manager", "blocking": true},
    {"confirm_id": "CF04", "category": "expert_review", "item": "<domain PI review of revision trade-offs>", "owner": "Principal Investigator", "blocking": true}
  ],
  "source_evidence": [
    {"evidence_id": "EV01", "file_path": "sources/...", "locator": "L12", "verbatim_anchor": "<exact short phrase copied verbatim from plan_context_digest.txt>", "used_for": "H1, V1 domain"}
  ],
  "uncertainty": [
    "<explicit input gaps, unpriced items, prospective contract assumptions, or non-executed validation limits>"
  ],
  "contract_overrides": {}
}
```

#### Domain-Specialized Breakthrough Fields (`candidate_plans[i].domain_specific`)
Populate the matching block whenever `domain_profile` applies so Stage 3 runs deterministic domain physics/geometry/compute checks:
- **`wet_lab`**: `{"plate_format_wells": 96, "edge_well_exclusion": true, "claimed_plates": 2, "reagent_dead_volume_overage_pct": 15, "randomization_and_blinding": "<scheme>"}` (Note: 96-well with `edge_well_exclusion=true` yields 60 usable wells/plate; 384-well yields 308).
- **`materials_synthesis`**: `{"composition_fractions": {"A": 0.6, "B": 0.4}, "batch_yield_mg": 250, "atmosphere_control": "<glovebox/inert gas spec>"}` + set `"destructive": false|true`, `"sample_batch_id"` (per distinct synthesis batch, e.g., `"B1"`, `"B2"`), and `"sample_mass_required_mg"` on characterization steps (verifier checks mass conservation **per `sample_batch_id`** against `batch_yield_mg` and catches destructive-before-nondestructive DAG order on each batch).
- **`numerical_simulation`**: `{"compute_jobs": [{"name": "mesh_conv", "runs": 4, "nodes": 1, "accelerators_or_cores_per_node": 4, "wall_hours_per_run": 2.0, "storage_gb_per_run": 25}], "compute_hours_cap": 100, "storage_gb_cap": 500, "convergence_study": "<mesh/dt refinement criteria>", "stability_criterion": "<CFL / residual tol>", "reproducibility_pin": "<solver version, container digest, seeds>"}`.

> **Precision & Physical-Consistency Guardrails (Zero Silly Defects)**:
> - **Exact Fractional-Hour Billing**: For hourly equipment items spanning non-integer hours (e.g., 110 min), pass `"quantity_minutes": 110` instead of truncated decimals (`1.8333`) so the engine computes exact `unit_price * (minutes / 60)` without `$0.01` rounding drift; ensure numbers cited in `executive_summary` match Stage 3 `computed_total_cost` to the cent.
> - **Consumable & Blank Fidelity**: Bill process-specific consumables ONLY for batches undergoing that process (e.g., never charge annealing ampoules for unannealed as-milled controls), and never copy sample-pellet/reagent parameters (e.g., pressing pressure or sample mass) onto empty blank-cell/background control steps.
> - **Clock vs. Dwell Clarity**: Distinguish campaign clock times (`[60, 300] min`) from relative dwell durations (`240 min dwell`), and never claim a step includes ramp/cooldown buffer if `duration_min` equals pure dwell time.
> - **Contract Adaptation**: Check `output_contract_keys` in `work/plan_context_digest.txt`. Standard keys are auto-mapped by Stage 3; if `case.json` defines special custom contract keys (e.g., `extra_unmapped_metric_count`), supply exact values in `contract_overrides` so `result.json` satisfies 100% of `output_contract`.

---

### Stage 3 — Deterministic Verification & Deliverable Finalization (1 Command; Optional 1 Fix Pass)

Run `plan_verifier_and_builder.py`:

```bash
python "<SKILL_DIR>/scripts/plan_verifier_and_builder.py" \
  --bundle "<WORK_DIR>/plan_bundle.json" \
  --contract-spec "<WORK_DIR>/contract_spec.json" \
  --digest "<WORK_DIR>/plan_context_digest.txt" \
  --output-dir "<OUTPUT_DIR>"
```

Inspect the printed JSON summary:
- It writes `<OUTPUT_DIR>/result.json`, `<OUTPUT_DIR>/experimental_plan.md`, and `<OUTPUT_DIR>/validation_report.json` in one pass (non-blocking `exit 0`), and reports `contract_coverage`, `host_path_clean`, and `result_json_valid` directly.
- If the summary flags **fixable** self-inflicted defects (e.g., parameter domain violation, exclusive booking overlap, DAG cycle, missing `inference_scope_impact`, or unmatched `verbatim_anchor`), fix `work/plan_bundle.json` once and re-run Stage 3.
- Do **not** force-hide genuine input conflicts (e.g., an intentionally infeasible baseline `P1` before budget revision `P2`—keep `P1` honestly flagged as over-budget to prove why `P2` is needed!).
- Once `contract_coverage == 1.0`, `host_path_clean == true`, and no fixable defects remain, **finish immediately without extra shell/grep verification steps**.

---

## 2. Optional Reference Guides & Reusable Templates

- Methodological DoE & control-confounder checklist: [references/doe-and-controls-checklist.md](references/doe-and-controls-checklist.md)
- Multi-version constraint revision playbook: [references/constraint-revision-playbook.md](references/constraint-revision-playbook.md)
- PDF/OCR fallback & missing-input/infeasible-constraint handling: [references/error-recovery.md](references/error-recovery.md)
- Reusable JSON bundle schema: [templates/plan_bundle_schema.json](templates/plan_bundle_schema.json)
- Reusable parameter-domain, schedule & budget sheet: [templates/resource-budget-schedule.csv](templates/resource-budget-schedule.csv)
- Minimal usage example (illustrative only): [examples/minimal_example/README.md](examples/minimal_example/README.md)
