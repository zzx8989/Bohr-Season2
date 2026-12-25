# Experimental Plan Generation & Refinement Skill (`challenge-cf1995b5`)

A zero-dependency (Python 3 standard library only), source-grounded Agent Skill for **generating, revising, and deterministically verifying** scientific experimental plans under real resource, pricing, booking, and finite-parameter-domain constraints.

## Key Capabilities

1. **Single-Pass Grounding (`scripts/context_indexer.py`)**
   - Indexes `case.json`, `task.md`, scientific literature (Markdown, text, JSON/JSONL, CSV/TSV, BibTeX, HTML, and raw PDFs via preinstalled `pdftotext` or Python PDF readers), and prospective resource/price/booking contracts into one line-numbered digest (`work/plan_context_digest.txt`).
   - Automatically detects duplicate files, extracts `output_contract` keys into `work/contract_spec.json`, and flags PDFs requiring OCR/render fallback without fabricating missing text.
2. **Deterministic Verification & Multi-Version Builder (`scripts/plan_verifier_and_builder.py`)**
   - **Real Arithmetic Engine**: Recomputes sample-size matrices (`arms` or factorial design) and line-item budgets (`unit_price × quantity`), compares against `budget_cap`, tracks unpriced items explicitly, and records any reconciliation deltas.
   - **Finite Parameter Domains & Equipment Ranges**: Verifies every step parameter against discrete `allowed_values` or `[min, max, step]` intervals and bound instrument `operating_ranges`.
   - **DAG Scheduling & Exclusive Booking Audit**: Runs Kahn topological sort (cycle & missing-dependency detection), computes serial vs. critical-path duration, and checks exclusive equipment overlaps, available booking windows, and max booking hours.
   - **3-Version Plan Diff & Scope Accountability**: Computes deterministic cost/duration/sample deltas across candidate versions (`v1`/`v2`/`v3`) and audits whether every revision explicitly states `change_reason` and `inference_scope_impact`.
   - **Three Domain-Specialized Breakthrough Modules**:
     - `wet_lab`: Microplate usable-well geometry (60 usable wells on 96-well plates / 308 on 384-well plates when `edge_well_exclusion=true`), plate count verification, dead-volume overage, and positive/negative/blank control completeness.
     - `materials_synthesis`: Precursor/composition closure check, single-batch yield (`batch_yield_mg`) vs. total characterization mass consumption, and topological enforcement that destructive characterization never precedes non-destructive characterization on the same sample batch.
     - `numerical_simulation`: Compute-hour (`runs × nodes × accelerators × wall_hours`) and storage (`GB`) budget reconciliation, discretization convergence check, stability criteria (CFL/residual), and reproducibility pinning.
   - **Dynamic Contract Finalization**: Maps all `case.json` `output_contract` keys into `/app/output/result.json` and renders peer-reviewable `/app/output/experimental_plan.md` plus `/app/output/validation_report.json` in a non-blocking single pass.

## Directory Layout

| Path | Purpose |
|---|---|
| [SKILL.md](SKILL.md) | Primary Agent execution manual (3-stage fast path, <= 10 steps) |
| [SUBMISSION.md](SUBMISSION.md) | Competition summary (Good Task / Good Artifact / Good Results) |
| [scripts/context_indexer.py](scripts/context_indexer.py) | Stage 1 input, PDF, and contract indexer (pure stdlib) |
| [scripts/plan_verifier_and_builder.py](scripts/plan_verifier_and_builder.py) | Stage 3 deterministic verifier, arithmetic engine, and renderer (pure stdlib) |
| [references/doe-and-controls-checklist.md](references/doe-and-controls-checklist.md) | Reusable DoE, confounder-control, and bias checklist |
| [references/constraint-revision-playbook.md](references/constraint-revision-playbook.md) | Playbook for budget, booking, stockout, and range-triggered revisions |
| [references/error-recovery.md](references/error-recovery.md) | PDF/OCR fallback, missing inputs, and infeasible-constraint handling |
| [templates/plan_bundle_schema.json](templates/plan_bundle_schema.json) | Canonical JSON Schema for `work/plan_bundle.json` |
| [templates/resource-budget-schedule.csv](templates/resource-budget-schedule.csv) | Reusable spreadsheet template for parameter domains, scheduling, and budgets |
| [examples/minimal_example/README.md](examples/minimal_example/README.md) | Illustrative end-to-end example (clearly marked as illustrative) |

## Requirements & Installation

- **Runtime**: Python 3.10+ standard library only (zero third-party `pip` dependencies required).
- **Optional PDF CLI**: `pdftotext` (or preinstalled `pypdf`/`pymupdf`/`pdfplumber`) for raw PDF extraction; `pdftoppm` + `tesseract` for scanned PDFs.
- **Usage in Harbor / DeepSeek Harness**: Place this folder under `/skills/weekly-skill` (or `.dsh/skills/experimental-plan-design-and-refinement`).

## Scope & Limitations

- **In Scope**: Experimental planning, variable/domain operationalization, control design, resource/schedule/budget arithmetic, multi-version constraint revision, risk/stop-loss matrices, and pre-execution confirmation checklists.
- **Out of Scope**: Open-ended literature review, post-hoc empirical data analysis/modeling, paper drafting, live vendor purchasing, or substituting for human EHS/IRB/PI safety and ethics approval.
- **Planning Honesty**: Organizer prospective pricing/booking contracts are never misrepresented as real lab availability, binding vendor quotes, or measured future experimental outcomes.

## Quick Self-Check

```bash
python -m py_compile scripts/context_indexer.py scripts/plan_verifier_and_builder.py
python scripts/context_indexer.py --input-dir examples/minimal_example --work-dir /tmp/exp_check_work
```
