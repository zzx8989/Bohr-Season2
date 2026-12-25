# Design of Experiments (DoE), Controls & Bias Review Checklist

Reusable methodological checklist for turning a research objective into an execution-ready experimental plan across **wet-lab biology**, **materials synthesis & characterization**, and **numerical simulation**.

---

## 1. Study Architecture & DoE Selection

| Research Objective | Recommended Design | Key Guardrails |
|---|---|---|
| Single factor dose/level response | Completely Randomized Design (CRD) or Randomized Complete Block Design (RCBD) | Block by operator, batch, plate, furnace run, or cluster node to isolate nuisance variance |
| 2–4 factors + interactions | Full Factorial (`2^k` or `3^k`) with center points | Verify total run count against budget & booking caps before locking replicates |
| >= 5 factors under tight budget | Fractional Factorial (Resolution IV+ to keep main effects unconfounded with 2FI) or Plackett-Burman screening | Explicitly state aliased higher-order interactions in `inference_scope_impact` |
| Continuous response optimization | Central Composite Design (CCD) or Box-Behnken Design (BBD) | Confirm axial/corner points stay strictly inside finite equipment operating ranges |
| Coupled physical + numerical validation | Paired V&V matrix (mesh/time-step convergence + benchmark calibration + parameter sweep) | Separate discretization error from physical model error before parameter tuning |

---

## 2. Mandatory Control-to-Confounder Mapping

Every identified confounder (`role: "confounder"`) must map to at least one **control group** or explicit **randomization/blocking** mechanism:

1. **Blank / Background Control**: Captures instrument baseline drift, reagent auto-fluorescence, substrate background (XRD/Raman holder), or solver zero-forcing stability.
2. **Negative / Vehicle / Sham Control**: Isolates solvent toxicity, buffer pH effect, bare substrate contribution, or unperturbed baseline mesh behavior.
3. **Positive / Reference Standard Control**: Confirms assay sensitivity and upper dynamic range (known active compound, certified NIST/reference material, or analytical benchmark solution).
4. **Dose / Time / Resolution Gradient**: Separates monotonic causal trend from single-point artifact or numerical dispersion.
5. **Replicate & Batch Control**: Distinguishes biological/synthesis batch variance (true independent replicates) from technical/measurement repeatability (avoid pseudoreplication!).

---

## 3. Domain-Specific Technical Checkpoints

### A. Wet-Lab Biology (`wet_lab`)
- **Microplate Geometry**: When `edge_well_exclusion=true` (evaporation/thermal edge protection), usable wells per plate drop to **60** (96-well) or **308** (384-well). Always compute `ceil(N_total / usable_wells)`.
- **Dead-Volume Overage**: Include 10–15% pipetting/reservoir overage in reagent cost and volume calculations.
- **Randomization & Blinding**: Randomize treatment placement across interior wells/plates and blind readout scoring where operator bias is plausible.
- **Biosafety & Ethics**: Explicitly flag BSL level, biohazard waste handling, and IRB/IACUC approval as blocking pre-execution confirmations.

### B. Materials Synthesis & Characterization (`materials_synthesis`)
- **Stoichiometry & Composition Closure**: Confirm precursor molar/mass ratios sum to 1.0 (or 100%) within tolerance and match target loading/concentration.
- **Single-Batch Mass Balance**: Confirm `batch_yield_mg >= sum(sample_mass_required_mg)` across all planned characterization & replicate tests (including retained archive sample).
- **Non-Destructive Before Destructive**: In the step DAG for any shared `sample_batch_id`, schedule non-destructive characterization (XRD, Raman, FTIR, optical/SEM surface, EIS) **strictly before** destructive assays (ICP-OES digestion, TGA/DSC, FIB cross-section, mechanical fracture, post-mortem teardown).
- **Atmosphere & Thermal Safety**: Verify furnace ramp rate, peak temperature, dwell time, pressure (MPa), and glovebox O2/H2O limits (`< ppm`) against instrument manuals and chemical hazard SOPs.

### C. Numerical Simulation (`numerical_simulation`)
- **Compute & Storage Arithmetic**: Compute `total_compute_hours = sum(runs × nodes × accelerators_or_cores × wall_hours_per_run)` and peak temporary storage (`GB`/`TB`), including checkpoint/restart overhead.
- **Discretization Convergence**: Include at least 3 grid/mesh or time-step refinement levels (e.g., coarse / medium / fine, Grid Convergence Index or relative norm `< threshold`) before full production sweeps.
- **Numerical Stability**: Specify explicit dimensionless or algebraic stability bounds (e.g., CFL condition, Von Neumann stability, solver residual tolerance, conservation error).
- **V&V & Reproducibility**: Pin solver version, container digest, hardware architecture, floating-point precision, and random seeds; pair production runs with an analytical or literature experimental validation anchor.
