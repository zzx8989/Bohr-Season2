# Error Recovery, PDF Fallback & Missing/Conflicting Input Policy

This guide defines safe, non-fabricating recovery procedures for degraded or adversarial inputs.

---

## 1. Raw PDF Extraction Fallback

When `context_indexer.py` reports a file under `pdf_issues`:

1. **`pdf_empty_text_needs_ocr`** (scanned PDF with no embedded text layer):
   - Check available CLI tools (`pdftoppm` and `tesseract`, listed under `pdf-render-tool` and `ocr-tool` in container resources).
   - Render pages to `<WORK_DIR>/pdf_pages/` and run OCR to `<WORK_DIR>/ocr_<stem>.txt`:
     ```bash
     mkdir -p "<WORK_DIR>/pdf_pages"
     pdftoppm -png -r 200 "<INPUT_DIR>/<rel_pdf>" "<WORK_DIR>/pdf_pages/page"
     for img in "<WORK_DIR>/pdf_pages"/page*.png; do tesseract "$img" stdout >> "<WORK_DIR>/ocr_text.txt"; done
     ```
   - Read `<WORK_DIR>/ocr_text.txt` and record `ocr_extracted` in `uncertainty` if OCR noise exists.
2. **`pdf_unavailable`** (no PDF reader/OCR available):
   - **Never** invent numbers, methods, or specifications from the filename.
   - Record the unreadable PDF path in `uncertainty`, keep all other readable sources grounded, and only set `status = "partial"` if the unreadable PDF was an indispensable primary input blocking core parameter/hypothesis grounding.

---

## 2. Missing Input Parameters, Prices, or Equipment Ranges

- **Missing unit price or quantity**: Include the item in `cost_items` with `"unit_price": null` (or `"quantity": null`) and `"pricing_basis": "UNSPECIFIED_IN_CONTRACT"`. Stage 3 will compute `computed_total_cost` over all priced items while transparently listing `unpriced_items`—never silently treat unknown cost as `0` without flagging it.
- **Missing budget cap or time cap**: Set `"budget_cap": null` / `"time_budget_min": null`; still compute exact total cost and critical-path duration and note the missing cap under `uncertainty`.
- **Missing equipment model or operating range**: Record `"model_or_spec": "UNSPECIFIED_IN_INPUT (confirmation required)"` and add a blocking item under `confirmation_checklist` (`category: "equipment_availability"`).

---

## 3. Infeasible Constraints (Hard Conflict with Zero Feasible Full Plan)

When constraints conflict mathematically (e.g., minimum valid control set alone exceeds `budget_cap`, or minimum required reaction dwell exceeds `available_windows`):

1. **Do NOT fabricate lower prices, shorter physics times, or drop all controls just to fake feasibility.**
2. **Do NOT abort or return `exit 2`.**
3. Produce all deliverables (`status = "completed"`) with:
   - `P1 (v1)`: scientifically valid baseline showing the exact deterministic shortfall (e.g., over budget by $X or over window by Y min).
   - `P2 (v2)`: closest constraint-minimized diagnostic/pilot plan explicitly marking whether feasibility is achieved or remains blocked, plus exact minimum budget/window delta required to unblock (`budget_margin` / `time_delta`).
   - `P3 (v3)`: alternative methodology or staged escalation proposal for PI sign-off.
   - Explicit `infeasible_constraint_diagnosis` entry in `uncertainty` and `confirmation_checklist`.

---

## 4. Non-Blocking Validation Discipline

`plan_verifier_and_builder.py` always writes `result.json`, `experimental_plan.md`, and `validation_report.json` and exits `0` for valid JSON bundles. Use `validation_report.json` to fix **accidental self-errors** (arithmetic typos, booking overlaps, DAG cycles, parameter out-of-domain mistakes, broken verbatim anchors) in at most 1 repair round, while preserving **honest input-driven warnings** (such as an intentionally over-budget baseline `P1` or unpriced contract line items).
