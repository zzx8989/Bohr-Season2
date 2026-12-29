# 13C NMR (CDCl3) Chemical Shift Prediction — Self-Contained Hybrid 3D PaiNN + 2D GNN + WL-HOSE Image (v2)

## Method Overview
- **Task**: `nmr-shift-prediction` (`c13-gold-normalized-v3`, `Score = 100 / (1 + mean_loss_ppm)`).
- **Architecture (Inference-Only, CPU-Only, Zero External Calls)**:
  1. **CDCl₃-Finetuned 3D PaiNN Ensemble (`CSP5-13C` + `CSP5q-13C`)**: initialized from Goodman-lab/CSP5 v0.3.3 (MIT License) and fine-tuned 4 epochs on strictly leak-free CDCl₃ competition loss (`csp5_cdcl3_ft.pt`, `csp5q_cdcl3_ft.pt`, holding out all 35,625 test SMILES and 8,979 Murcko scaffolds). Ensemble center: `0.55 * CSP5 + 0.45 * CSP5q`.
  2. **Atom-Local Sparse Routed Full-Element 2D GNN (`ChemNMR2DNet`)**: `GNN2D-13C/fold0_fp16.pt` (13.77 MB, pure PyTorch + RDKit, full periodic table Z=0..118 + formal charge + bond/stereo + HALA descriptors + SPD-biased Graphormer attention), trained on strictly leak-free `nmrexp_cdcl3_train` (793,889 spectra). Routes **only** carbons within 1–3 bonds of non-CSP5 elements (`w_unk_d1=1.0, d2=0.85, d3=0.30, far=0.0, chg=0.0, raw=0.35`) and rescues 3D embedding/guard failures directly (0 fallback on held-out suites).
  3. **Deterministic WL-HOSE Environment Table (`hose_prior_train.json.gz`)**: 64-bit FNV-1a/SplitMix64 WL-HOSE radii 1–4 built strictly from leak-free train splits (Exp22K shifts + 794K CDCl₃ OOD environment frequencies).
  4. **Exact 16-Feature `tau=0.90` Pinball Radius Calibrator (`radius_calibrator.json`)**: fitted on production-matched features (`q_rad, q_skew, gnn_rad, conf_std, family_diff, gnn_fold_std, inv_log_cdcl3_c2, inv_log_cdcl3_c3, hose_iqr`, chemical-shift regime indicators, `du<=2`, `dc<=1`, `is_retry_or_raw`, `csp5_repaired`).
  5. **Inference Pipeline** (`/opt/solution/predict.py`):
     - Strict local asset verification (9 declared assets); any missing/corrupt asset or unavailable requested CUDA device exits non-zero immediately with zero silent fallback.
     - Canonical isomeric SMILES multi-fragment parsing and deterministic seeded `ETKDGv3` + MMFF94/UFF conformer generation (`num_conformers=5`, `adaptive_conformers=true`, `ff_max_iters=200`, `prune_rms_thresh=0.25`, keeping `ETKDG_raw` conformers for unsupported FF elements and preserving chirality before relaxing in Retry-3D).
     - Vectorized NumPy `reduceat` Boltzmann aggregation (`T=298.15 K` or row `temperature_K`, per-conformer `[-30, 260]` ppm physical window & >=50% stability majority guard, `q_rad <= 40` ppm guard).
     - RDKit `CanonicalRankAtoms(breakTies=False, includeChirality=True)` symmetry deduplication with acyclic amide restricted-rotation protection (`protect_cyclic_amide=false`) and bounded-diameter merging (`merge_threshold_ppm=0.40`).
     - Last-resort hybridization prior (`prior_c13.json`, logged to `stderr`) strictly for unparseable/zero-carbon inputs or total failure.

## Data Sources, Leak Prevention & Licenses
- **NMRexp 13C**: Zenodo DOI `10.5281/zenodo.17296666` (CC-BY 4.0).
- **CSP5 Official Splits & Base Checkpoints**: Zenodo DOI `10.5281/zenodo.23668018` (`CSP5_data.tar.gz`, SHA-256 `95a76f869e0a8ebf7214980319455ee6ad27a3b48a888bcd37c780714a6f8084`) and `Goodman-lab/CSP5` v0.3.3 (MIT License).
- **Zero Test Leakage**: `nmrexp_cdcl3_train` (793,889 spectra) and WL-HOSE tables explicitly excluded `35,625` test SMILES and `8,979` Murcko scaffolds overlapping the official held-out `scaffold-doi` test splits. No training runs in the container.

## Pinned Dependencies (Base: `registry.dp.tech/dptech/ubuntu:ubuntu24.04-py3.12`)
- `torch==2.16.0+cpu`, `numpy==2.5.5`, `pandas==3.1.2`, `pyarrow==27.0.0`, `scipy==1.18.1`, `scikit-learn==1.10.0`, `tqdm==4.70.2`, `rdkit==2026.9.3`, `csp5==0.3.3` (`--no-deps`)
- Deterministic seeds: global `random`/`numpy`/`torch` pinned to `0`; per-fragment embedding seed from canonical isomeric SMILES MD5 (`^ 0xF00D & 0x7FFFFFFF`).

## Held-Out CPU Production Validation (`eval_v2_suite.py`, `torch==2.16.0+cpu`, `nconf=5`, `ff_max_iters=200`)

| Split / Slice | Metric | v1 Baseline (`nmr-13c-csp5:v3`) | **v2 Final (`cdcl3_ft` + `GNN2D` + `Cal`)** | Delta |
|---|---|---:|---:|---:|
| **`strict_clean` (N=400)** | `score_v3` / `loss_ppm` | 68.487 / 0.4601 | **69.459 / 0.4397** | **+0.972** |
| | `score_sym` / `hungarian_mae` | 68.621 / 0.6582 | **69.511 / 0.6487** | **+0.890 / -0.0095** |
| | `uncertainty_loss` / `fb` | 0.0462 / 0 | **0.0397 / 0** | **-0.0065** |
| | `year>=2024` (n=27) | — | **70.132** (`hung=0.6068`) | — |
| | CPU `ms/mol` (10k est.) | 240.5 ms (2,405 s) | **246.0 ms (2,460 s / 41.0 min)** | +2.3% (5.8x margin) |
| **`hard_tail` (N=200)** | `score_v3` / `loss_ppm` | 56.098 / 0.7826 | **59.309 / 0.6861** | **+3.211** |
| | `score_sym` / `hungarian_mae` | 56.391 / 1.3585 | **59.661 / 1.1924** | **+3.270 / -0.1661** |
| | `uncertainty_loss` / `fb` | 0.0904 / 1 | **0.0610 / 0** | **-0.0294 / fb 1->0** |
| | `year>=2024` (n=17) | — | **67.633** (`hung=0.9046`) | — |
| | CPU `ms/mol` (10k est.) | 203.2 ms (2,032 s) | **248.5 ms (2,485 s / 41.4 min)** | 5.8x margin |
| Hard Bucket: `non_csp5_elem` (n=52) | `score_v3` | 38.10 | **43.70** | **+5.60** |
| Hard Bucket: `small_heavy_lt20` (n=34) | `score_v3` | 44.79 | **57.12** | **+12.33** |
| Hard Bucket: `cf_cp_ci_or_sf` (n=63) | `score_v3` / `fb` | 64.68 / 1 | **66.15 / 0** | **+1.47** |
| Hard Bucket: `charge_or_salt` (n=53) | `score_v3` | 58.66 | **59.34** | **+0.68** |
| Hard Bucket: `cyclic_amide_iminium` (n=49) | `score_v3` | 68.19 | 67.53 | -0.66 |
| Hard Bucket: `rot0_nonarom_ring` (n=28) | `score_v3` | 59.49 | 57.28 | -2.21 |
| **`full_e22k` (N=300)** | `score_v3` / `loss_ppm` | 80.460 / 0.2429 | 79.326 / 0.2606 | -1.134 (CDCl₃ FT domain shift) |
| | CPU `ms/mol` (10k est.) | 68.2 ms (682 s) | **46.7 ms (467 s / 7.8 min)** | faster |

### Key Ablations & Selection Rationale
- **CDCl₃ Finetuning (`CSP5-13C` / `CSP5q-13C`, 4 ep)**: held-out trainer val `65.566 -> 66.137 (+0.571)` (`hard 59.962 -> 60.785`) and `65.688 -> 66.216 (+0.528)` (`hard 60.126 -> 60.792`).
- **4-Model `blend50` Rejected by CPU Latency Gate**: CPU 100-mol benchmark measured `504.1 ms/mol` (`5,041 s / 84.0 min` per 10k > `3,600 s` budget). Selected 2-model `ft100` (`strict_clean +0.383` over `orig`, `cdcl3_weighted +0.256`, `246.0 ms/mol` full suite).
- **5-Fold OOF `tau=0.90` Pinball Calibrator (zero-skew production features, `l2=1e-3, w_lo=0.0`)**: `clean +0.094`, `hard +0.418` over fixed `q_scale=0.85` (active weights: `q_rad=0.305, q_skew=0.038, gnn_rad=0.223, conf_std=0.941, fam_diff=0.134, reg_50_100=0.053, du<=2=0.407, dc<=1=0.054, is_raw=0.450`).
- **Domain Shift Disclosure**: `full_e22k` dipped `-1.134` vs v1 because the competition evaluates 100% CDCl₃ NMRexp-style spectra and `ft100` specialized directly on leak-free CDCl₃ competition loss (`strict_clean +0.972`, `hard_tail +3.211`).

## Model Assets (9/9 Declared in `memo.json`)
- `/opt/solution/models/CSP5-13C/cdcl3_ft.pt` (17.51 MB)
- `/opt/solution/models/CSP5q-13C/cdcl3_ft.pt` (17.64 MB)
- `/opt/solution/models/CSP5q-13C/model_metadata.json`
- `/opt/solution/models/GNN2D-13C/fold0_fp16.pt` (13.77 MB)
- `/opt/solution/models/hose_prior_train.json.gz` (6.67 MB)
- `/opt/solution/models/preprocessor_orig.p`
- `/opt/solution/config.json`
- `/opt/solution/prior_c13.json`
- `/opt/solution/radius_calibrator.json`

Exact SHA-256 digests are generated and verified by `sync_memo.py` into `memo.json`.

## Resource Budget & Build/Run Commands
- **Target resources**: `16 CPU`, `64 GiB RAM`, CPU-only (no GPU dependency required inside container). Estimated 10,000-molecule runtime: **~41 min (~2,460 s)**, **~5.8x safety margin** below the 14,400 s limit.
- **Entrypoint**: `/opt/solution/run.sh --task /input/nmr-shift-prediction/instruction.md` (Unix LF, `chmod 0755`, outputs `/root/code/predictions.json`).
- **Build & Push (Docker Linux/amd64, reusing cached base+venv layer)**:
  ```bash
  docker build --platform linux/amd64 \
    -t registry.dp.tech/dptech/dp/native/prod-4685066/4609258/nmr-13c-csp5:v4 .
  bohr image push registry.dp.tech/dptech/dp/native/prod-4685066/4609258/nmr-13c-csp5:v4 \
    nmr-13c-csp5:v4 --project-id 4685066 --profile seu --timeout 1h
  ```
- **Offline Container Preflight**:
  ```bash
  python3 asset/tools/check_submission.py . --show-command /input/nmr-shift-prediction/instruction.md
  python3 asset/tools/check_image.py . --task-view dev/view --cpu-only --report image-preflight-v4.json
  ```

## Final Image Digest & Preflight Status
- **Final Immutable Image (v2)**: `registry.dp.tech/dptech/dp/native/prod-4685066/4609258/nmr-13c-csp5@sha256:97ebf885f19691a24b712362f383338535a2d4eb3e0358f06e01028e185fad84`
- **Bohrium Image ID**: `230612` (`nmr-13c-csp5:v4`, project `4685066`, status `available`)
- **Platform & Size**: `linux/amd64`, compressed registry size `1,631,723,345` bytes (`1.52 GiB`), unpacked image size `5,869,664,508` bytes (`5.47 GiB`).
- **Offline Container Verification (`--platform linux/amd64 --network none --cpus 16 --memory 64g`)**:
  - Entrypoint & 9/9 model artifact SHA-256 verification: `ENTRYPOINT_AND_MODEL_ASSETS_VERIFIED 9` (Unix LF, executable `/opt/solution/run.sh`, no baked `/root/code/predictions.json`).
  - Public task view execution: cold load `1.98s` (`device=cpu, csp5q=True, ft=False, gnn2d=1, hose=True, cal=True`), predicted 2 molecules in `2.72s`, exit code `0`.
  - Official `validate_submission.py`: `VALID` (`pred_sha256=9d3a53a91aaaa1c9a0ddfe6ac016c9abcc576a9cd870eac4bf9480f461f488c4`).
  - Container negative tests (empty dir mounted over weights): `missing_gnn2d_dir exit=1` (`output_created=False`), `missing_csp5_dir exit=1` (`output_created=False`).
- **Previous Baseline Image (v1 submission `attempt_id=198273`, official `60.0391`)**: `registry.dp.tech/dptech/dp/native/prod-4685066/4609258/nmr-13c-csp5@sha256:493e6c7d274f347ea92ef02741f508518d86f6f8c074ada2974d2ffb990d3ff9` (ID `230020`, `nmr-13c-csp5:v3`).
- **Registry Sharing**: Share image version `nmr-13c-csp5:v4` (ID `230612`) with `playground-arena@dp.tech` (UID `4700493`) in the Bohrium Web UI before formal evaluation.
