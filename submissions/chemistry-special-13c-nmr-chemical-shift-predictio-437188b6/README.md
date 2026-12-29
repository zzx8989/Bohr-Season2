# 13C NMR (CDCl3) Chemical Shift Prediction — Self-Contained CSP5/CSP5q Image

## Method Overview
- **Task**: `nmr-shift-prediction` (`c13-gold-normalized-v3`, `Score = 100 / (1 + mean_loss_ppm)`).
- **Models (Pretrained, Inference-Only, CPU-Only)**:
  - `CSP5-13C` (MIT License, Goodman-lab/CSP5 v0.3.3, solvent-conditioned 3D PaiNN checkpoint trained on NMRexp + Exp22K assigned 13C spectra).
  - `CSP5q-13C` (MIT License, Goodman-lab/CSP5 v0.3.3, solvent-conditioned 99-quantile 3D PaiNN checkpoint with validation-fitted calibration metadata).
- **Inference Pipeline** (`/opt/solution/predict.py`):
  1. Strict local asset loading (`best_model.pt` x2, `model_metadata.json`, `preprocessor_orig.p`, `config.json`, `prior_c13.json`); any missing/corrupt asset or unavailable requested CUDA device exits non-zero immediately with no silent fallback.
  2. Multi-fragment canonical isomeric SMILES parsing (salts retain carbon-containing fragments) and deterministic per-fragment seeded 3D conformer generation (`num_conformers=5`, `adaptive_conformers=true`, `ETKDGv3` + MMFF/UFF, with logged Retry A/B geometry cascade for strained/stereochemically difficult molecules).
  3. Batched `CSP5-13C` + `CSP5q-13C` inference conditioned explicitly on `solvent="CDCl3"`.
  4. Vectorized NumPy `reduceat` Boltzmann conformer aggregation (`T=298.15 K`, strictly isolated per `molecule_id` with logged median fallback only when a molecule lacks finite force-field energies).
  5. Ensemble center blend (`0.55 * CSP5-13C + 0.45 * CSP5q-13C`) and calibrated per-atom uncertainty half-width (`max(0.2, 0.85 * 0.5 * (q95 - q05))`).
  6. Chemical symmetry deduplication via `RDKit CanonicalRankAtoms(breakTies=False, includeChirality=True)` with acyclic amide C-N restricted-rotation protection, median group center, and bounded-diameter close-peak merging (`merge_threshold_ppm=0.40`, preventing single-linkage chaining avalanches).
  7. Declared last-resort chemistry hybridization prior (`prior_c13.json`, logged to `stderr`) strictly for invalid SMILES, zero-carbon molecules, or unrecoverable geometry/guard failures.

## Data Sources & Licenses
- **NMRexp 13C**: Zenodo DOI `10.5281/zenodo.17296666` (CC-BY 4.0).
- **CSP5 Official Splits & Checkpoints**: Zenodo DOI `10.5281/zenodo.23668018` (`CSP5_data.tar.gz`, SHA-256 `95a76f869e0a8ebf7214980319455ee6ad27a3b48a888bcd37c780714a6f8084`) and `Goodman-lab/CSP5` v0.3.3 (MIT License).
- **Validation Protocol**: Strictly held-out `scaffold-doi` splits (`NMRexp-13C-scaffold-doi_split.jsonl` filtered to `13C NMR` + `CDCl3`, and `CSP5-13C-scaffold-doi_split.json` on `Exp22K_13C_entries.pkl`). No training occurs in the container.

## Pinned Dependencies (Base: `registry.dp.tech/dptech/ubuntu:ubuntu24.04-py3.12`)
- `torch==2.16.0+cpu`, `numpy==2.5.5`, `pandas==3.1.2`, `pyarrow==27.0.0`, `scipy==1.18.1`, `scikit-learn==1.10.0`, `tqdm==4.70.2`, `rdkit==2026.9.3`, `csp5==0.3.3` (`--no-deps`)
- Random seeds: global `random`/`numpy`/`torch` pinned to `0`; per-fragment embedding seed derived deterministically from canonical isomeric SMILES MD5 (`^ 0xF00D & 0x7FFFFFFF`).

## Held-Out Local Validation Evidence (`scorer_v3.py`, `c13-gold-normalized-v3`)
- **Primary 8-config benchmark (`seed=101`, N=500 each)**:
  - `C1` (`CSP5`, `nconf=1`, `r=1.0`, `tau=0.0`): NMRexp `56.943`, Exp22K `57.786` (`10k` est. `9.8 min` / `2.0 min`).
  - `C4` (`BLEND`, `nconf=3` Boltz, `q90*1.0`, `tau=0.0`): NMRexp `58.382`, Exp22K `59.028` (`10k` est. `31.0 min` / `8.5 min`).
  - `C8` (`BLEND`, `nconf=5` Boltz, `q90*1.0`, `tau=0.15`): NMRexp `59.026`, Exp22K `60.031` (`10k` est. `50.2 min` / `13.8 min`).
- **Cached multi-seed ablation (`seed=101` + independent `seed=202`, N=500 each)**:
  - Boltzmann vs Median (`nconf=5`): `59.062` vs `58.201` (`+0.861` avg on `seed=101`).
  - `nconf=5` vs `nconf=3` (locked core): `4-way mean 56.558` vs `56.264` (`+0.294` across all 4 splits; note `Exp22K seed=202` includes outlier `E22K_3104` loss `253.26 ppm`).
  - Zenodo legacy solvent-agnostic `CSP5-13C.pt` rejected (`-0.948` at `zen_w=0.15`).
- **Fine sweep (`seed=303`, `NMRexp N=1000` + `Exp22K N=500`, `nconf=5`)**:
  - `q_scale` peaks at `0.8-0.9` (`NMR1000`: `60.882-60.887`, `E22K500`: `54.353-54.366`); selected `0.85`.
  - `merge_threshold_ppm` peaks cleanly at `0.40` (`NMR1000`: `60.486 -> 60.811 -> 60.887 -> 60.999 -> 61.060 -> 61.021` at `tau=0.0/0.15/0.25/0.35/0.40/0.50`; `E22K500`: `52.664 -> 53.656 -> 54.353 -> 54.450 -> 54.504 -> 54.483`).
  - `nconf=8` gains only `+0.043` over `nconf=5` at `+43%` latency (`69.6m` vs `48.8m` per 10k); locked `nconf=5`.

## Model Assets (Declared in `memo.json`)
- `/opt/solution/models/CSP5-13C/best_model.pt`
- `/opt/solution/models/CSP5q-13C/best_model.pt`
- `/opt/solution/models/CSP5q-13C/model_metadata.json`
- `/opt/solution/models/preprocessor_orig.p`
- `/opt/solution/config.json`
- `/opt/solution/prior_c13.json`

Exact SHA-256 digests are generated and verified by `sync_memo.py` into `memo.json`.

## Resource Budget & Build/Run Commands
- **Target resources**: `16 CPU`, `64 GiB RAM`, CPU-only (no GPU dependency required inside container). Estimated 10,000-molecule runtime: **~46-50 min** (~2,800-3,000 s), **~4.8x safety margin** below the 14,400 s limit.
- **Entrypoint**: `/opt/solution/run.sh --task /input/nmr-shift-prediction/instruction.md` (Unix LF, `chmod 0755`, outputs `/root/code/predictions.json`).
## Build Notes & Reproducibility
- `Dockerfile` sets `PIP_CONFIG_FILE=/dev/null` strictly on the `pip install` command line to bypass the base image's hardcoded internal proxy (`/root/.pip/pip.conf`), without modifying base configs or baking any personal proxy into the final image.
- **Build & Push (Docker Linux/amd64)**:
  ```bash
  bohr image build --mode local -p seu --project-id 4685066 \
    --context . --dockerfile ./Dockerfile --name nmr-13c-csp5:v2 -o json
  bohr image push 'registry.dp.tech/dptech/dp/native/prod-4685066/4609258/nmr-13c-csp5:v2' \
    'nmr-13c-csp5:v3' --project-id 4685066 --profile seu --timeout 1h
  ```
- **Offline Container Preflight**:
  ```bash
  python3 asset/tools/check_submission.py . --show-command /input/nmr-shift-prediction/instruction.md
  python3 asset/tools/check_image.py . --task-view dev/view --cpu-only --report image-preflight.json
  ```

## Final Image Digest & Preflight Status
- **Final Immutable Image**: `registry.dp.tech/dptech/dp/native/prod-4685066/4609258/nmr-13c-csp5@sha256:493e6c7d274f347ea92ef02741f508518d86f6f8c074ada2974d2ffb990d3ff9`
- **Bohrium Image ID**: `230020` (`nmr-13c-csp5:v3`, project `4685066`, status `available`)
- **Platform & Size**: `linux/amd64`, compressed registry size `1,611,453,097` bytes (`1.50 GiB`), unpacked image size `5,827,797,535` bytes (`5.43 GiB`).
- **Offline Container Verification (`--platform linux/amd64 --network none --cpus 16 --memory 64g`)**:
  - Entrypoint & 6/6 model artifact SHA-256 verification: `ENTRYPOINT_AND_MODEL_ASSETS_VERIFIED 6` (Unix LF, executable `/opt/solution/run.sh`, no baked `/root/code/predictions.json`).
  - Public task view execution: cold load `0.95s`, predicted 2 molecules in `1.79s`, exit code `0`.
  - Official `validate_submission.py`: `VALID` (`pred_sha256=ee68a53c6d4632a979fc168f3887ea6f315191f1fcec748cfe9b3bcd21a22305`).
  - Container negative test (removed `/opt/solution/models/CSP5-13C/best_model.pt`): `exit=1` (hard fail, no output file created).
- **Registry Sharing**: Share image version `nmr-13c-csp5:v3` (ID `230020`) with `playground-arena@dp.tech` (UID `4700493`) before formal evaluation.
