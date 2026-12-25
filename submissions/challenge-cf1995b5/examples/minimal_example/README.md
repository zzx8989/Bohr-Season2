# Minimal Illustrative Example (Not a Formal Competition Case)

> **Notice**: All files in `examples/minimal_example/` are **synthetic illustrative examples** demonstrating the Skill's CLI interface, finite-domain validation, multi-version revision arithmetic, and output format. They are **not** formal competition test cases or pre-computed answers.

## Files

- [sample_case.json](sample_case.json): Minimal illustrative `case.json` for a synthetic enzyme-inhibition assay (`wet_lab` profile) with a prospective budget cap, finite concentration domain, and 3-version revision requirement.
- [sample_result_preview.json](sample_result_preview.json): Illustrative excerpt of the verified structured output produced by `plan_verifier_and_builder.py` (showing 96-well edge-exclusion plate count verification and budget reconciliation).

## Example Invocation

```bash
# Stage 1: Index input files into a single line-numbered digest
python ../../scripts/context_indexer.py \
  --input-dir . \
  --work-dir ./demo_work

# Stage 2: Agent writes ./demo_work/plan_bundle.json grounded in ./demo_work/plan_context_digest.txt

# Stage 3: Deterministically verify arithmetic, domains, DAG bookings & render deliverables
python ../../scripts/plan_verifier_and_builder.py \
  --bundle ./demo_work/plan_bundle.json \
  --contract-spec ./demo_work/contract_spec.json \
  --digest ./demo_work/plan_context_digest.txt \
  --output-dir ./demo_output
```
