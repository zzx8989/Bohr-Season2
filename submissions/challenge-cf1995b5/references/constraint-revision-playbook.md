# Constraint-Triggered Revision & Multi-Version Playbook

When a research scenario imposes **budget tightening**, **booking conflicts**, **reagent/equipment unavailability**, or **finite-domain violations**, produce **3 versioned candidate plans** (`P1/v1`, `P2/v2`, `P3/v3`) with transparent arithmetic and explicit `inference_scope_impact`.

---

## 1. Canonical Three-Version Structure (Adapt to `case.json` Triggers)

| Version | Role | Typical Construction | Required Accountability |
|---|---|---|---|
| **P1 (`v1`)** | Full Scientific Baseline | Highest statistical power / full factor grid / ideal equipment prior to or exposing tight constraints | Establish exact baseline sample count, cost, and critical path; honestly show which constraints (if any) are violated |
| **P2 (`v2`)** | Primary Constraint-Compliant Revision | Recommended executable plan resolving budget, booking, or stockout constraints while preserving primary hypothesis H1 | State exact `change_reason`, verified cost/time savings vs. `v1`, and exact `inference_scope_impact` |
| **P3 (`v3`)** | Fallback / De-Risked or Minimal-Viable Gate | Alternative equipment/reagent path, two-stage Go/No-Go pilot, or ultra-low-budget screening version | State trigger condition for switching from `P2` to `P3` and what secondary hypotheses are deferred |

---

## 2. Four Constraint Revision Strategies & Their Scope Impacts

### Strategy A — Budget Tightening (`computed_total_cost > budget_cap`)
1. **First preserve**: Primary hypothesis `H1`, positive & negative/blank controls, and minimum independent replicates (`n >= 3` where feasible).
2. **Preferred levers (in order of least scientific damage)**:
   - Switch from full factorial to **fractional factorial** or **center-point + boundary screening** (impact: higher-order interactions aliased/untested).
   - Split into a **two-stage sequential design** (Stage A pilot on critical conditions -> Go/No-Go -> Stage B expansion) so `P2` fits inside current budget cap (impact: full curve characterization deferred pending Stage A gate).
   - Reduce technical replicates before reducing biological/synthesis independent replicates (impact: slightly wider measurement variance, true batch inference preserved).
   - Substitute qualified lower-cost consumables/compute tiers explicitly marked `substitutable` in input contracts (impact: requires equivalence verification / re-calibration check).

### Strategy B — Exclusive Equipment Booking / Time-Window Conflict
1. **Parallelize independent non-conflicting steps** (e.g., solution prep while instrument warms up, or non-competing characterization queues) to shorten critical path without losing samples.
2. **Stagger exclusive bookings** across distinct `available_windows` so `end_a <= start_b` (zero overlap).
3. **Shift to qualified secondary instrument** listed in the contract (record operating-range differences and cross-instrument calibration control).

### Strategy C — Reagent Stockout / Instrument Downtime
1. Check `substitutability` in the input contract:
   - If `substitutable_with_requalification`: switch to approved alternative, add a bridge/reference control, and flag recalibration under `confirmation_checklist`.
   - If `non_substitutable`: do **not** invent a fake substitute; mark affected sub-hypothesis as deferred in `P2`/`P3` and record `dependency_unavailable` in `uncertainty`.

### Strategy D — Finite Parameter Domain / Operating Range Violation
1. Clamp or snap offending setpoints strictly inside the intersection of `finite_parameter_domain` and `equipment.operating_ranges`.
2. Explicitly document in `inference_scope_impact` that regimes outside the clamped range remain untested and cannot be extrapolated as verified fact.

---

## 3. Mandatory Revision Audit Fields

Every revised plan (`v2`, `v3`) must include:
- `scenario_trigger`: exact constraint event from input (e.g., "25% budget reduction to $3,600 and Furnace-A unavailable on Day 2").
- `change_reason`: concise engineering/scientific justification for each cut or substitution.
- `inference_scope_impact`: explicit statement of what statistical power, parameter regime, interaction term, or secondary hypothesis is narrowed or deferred.
- Verified deterministic deltas (`cost_delta`, `duration_delta_min`, `sample_delta`) generated automatically by `plan_verifier_and_builder.py`.
