#!/usr/bin/env python3
"""Offline self-contained 13C NMR (CDCl3) chemical shift predictor using CSP5."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import torch
from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem, Lipinski, rdMolDescriptors
from rdkit.Chem.rdchem import Mol

from csp5._runtime import cascade_core as core
from csp5.api import (
    DEFAULT_BOLTZMANN_TEMPERATURE_K,
    GAS_CONSTANT_KCAL_PER_MOL_K,
    MIN_CONFORMER_DISTANCE_ANGSTROM,
    _ReleaseGraphPreprocessor,
    _atom_indices_for_nucleus,
    _geometry_failure_reason,
    _guard_dropped_molecule_ids,
    _shift_guard_kwargs,
    _solvent_ids_for,
)
from csp5.model_registry import SOLVENT_VOCAB, resolve_solvent

from symmetry import aggregate_carbon_peaks, merge_close_peaks

RDLogger.DisableLog("rdApp.*")

MAX_OUTPUT_BYTES = 10 * 1024 * 1024
MAX_ABS_PPM = 1_000_000.0
MAX_PEAKS = 256
SHIFT_MIN_PPM = -50.0
SHIFT_MAX_PPM = 300.0


def _pin_deterministic_rng(seed: int = 0) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def _require_regular_file(path: Path, label: str) -> Path:
    if not path.exists() or path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f"Required {label} missing or not a regular file: {path}")
    return path


def _load_local_csp5_artifacts(
    weights_path: Path,
    preprocessor_path: Path,
    *,
    device: str,
    n_neighbors: int = 20,
    cutoff: float = 5.0,
):
    """Load CSP5 artifacts strictly from explicit local files (never downloads)."""
    _require_regular_file(weights_path, "model weights")
    _require_regular_file(preprocessor_path, "preprocessor")

    if device == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("Configured device='cuda' but CUDA is unavailable; refusing silent CPU fallback.")
        resolved_device = "cuda"
    elif device == "cpu":
        resolved_device = "cpu"
    else:
        raise ValueError(f"Unsupported explicit device setting: {device!r} (use 'cpu' or 'cuda')")

    runtime_dir = Path(core.__file__).resolve().parent / "Predict_SMILES_FF"
    artifacts = core.load_artifacts(
        model_dir=runtime_dir,
        weights_path=weights_path,
        preprocessor_path=preprocessor_path,
        device=resolved_device,
        output_scale=1.0,
        output_bias=0.0,
        output_affine_source="csp5_default",
        output_quantile_scale=1.0,
    )
    legacy_preprocessor = getattr(artifacts, "preprocessor", None)
    if legacy_preprocessor is None:
        raise RuntimeError(f"Loaded artifacts from {weights_path} have no graph preprocessor")
    artifacts.preprocessor = _ReleaseGraphPreprocessor(
        legacy_preprocessor,
        n_neighbors=int(n_neighbors),
        cutoff=float(cutoff),
    )
    return artifacts


def _canonical_key(mol_no_h: Mol) -> str:
    work = Chem.Mol(mol_no_h)
    for atom in work.GetAtoms():
        atom.SetAtomMapNum(0)
    key = Chem.MolToSmiles(work, canonical=True, isomericSmiles=True)
    if not key:
        raise ValueError("Failed to build canonical isomeric SMILES")
    return key


def _seed_from_key(key: str) -> int:
    return (int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16) ^ 0xF00D) & 0x7FFFFFFF


def _single_conformer_mol(mol: Mol, conf_id: int) -> Mol:
    out = Chem.Mol(mol)
    conf = mol.GetConformer(int(conf_id))
    out.RemoveAllConformers()
    out.AddConformer(Chem.Conformer(conf), assignId=True)
    out.SetProp("ConfId", str(conf_id))
    return out


def _optimize_conformers(mol: Mol, conf_ids: Sequence[int], ff_max_iters: int) -> List[dict]:
    mmff_has = AllChem.MMFFHasAllMoleculeParams(mol)
    mmff_props = AllChem.MMFFGetMoleculeProperties(mol) if mmff_has else None
    uff_has = AllChem.UFFHasAllMoleculeParams(mol) if hasattr(AllChem, "UFFHasAllMoleculeParams") else True

    records: List[dict] = []
    for cid in conf_ids:
        energy = None
        method = None
        optimized = False
        if mmff_has:
            try:
                status = AllChem.MMFFOptimizeMolecule(mol, maxIters=int(ff_max_iters), confId=int(cid))
            except Exception:
                status = -1
            if status in (0, 1):
                try:
                    ff = AllChem.MMFFGetMoleculeForceField(mol, mmff_props, confId=int(cid))
                    e_val = float(ff.CalcEnergy())
                    energy = e_val if math.isfinite(e_val) else None
                except Exception:
                    energy = None
                method = "MMFF"
                optimized = True

        if not optimized and uff_has:
            try:
                status = AllChem.UFFOptimizeMolecule(mol, maxIters=int(ff_max_iters), confId=int(cid))
            except Exception:
                status = -1
            if status in (0, 1):
                try:
                    ff = AllChem.UFFGetMoleculeForceField(mol, confId=int(cid))
                    e_val = float(ff.CalcEnergy())
                    energy = e_val if math.isfinite(e_val) else None
                except Exception:
                    energy = None
                method = "UFF"
                optimized = True

        if optimized:
            m_single = _single_conformer_mol(mol, int(cid))
            if _geometry_failure_reason(m_single) is None:
                records.append(
                    {
                        "mol": m_single,
                        "conformer_id": int(cid),
                        "energy": energy,
                        "energy_method": method,
                    }
                )

    if records:
        records = core._rank_conformer_records(records)
    return records


def _embed_canonical_primary(
    mol_no_h: Mol,
    *,
    num_conformers: int,
    max_embed_tries: int,
    ff_max_iters: int,
    time_budget_s: float,
    adaptive_conformers: bool,
) -> Tuple[List[dict], str | None]:
    """Fast O(N) canonical 3D embedding without exponential explicit-H GetSubstructMatch."""
    key = _canonical_key(mol_no_h)
    canonical_no_h = Chem.MolFromSmiles(key)
    if canonical_no_h is None:
        return [], "canonical_parse_failed"
    canonical_mol = Chem.AddHs(canonical_no_h)
    base_seed = _seed_from_key(key)
    target_confs = core._effective_num_conformers(
        canonical_no_h, requested=int(num_conformers), adaptive=bool(adaptive_conformers)
    )

    conf_ids: List[int] = []
    if core._should_use_2d_coords_fallback(canonical_no_h):
        conf_ids = core._add_2d_conformers_with_z_jitter(canonical_mol, base_seed, num_conformers=target_confs)
    else:
        params = AllChem.ETKDGv3()
        if hasattr(params, "timeout"):
            params.timeout = 5
        started = time.monotonic()
        stereo_fail = False
        out_of_time = False
        for attempt in range(max(1, int(max_embed_tries))):
            if attempt > 0 and time_budget_s > 0 and (time.monotonic() - started) >= time_budget_s:
                out_of_time = True
                break
            canonical_mol.RemoveAllConformers()
            params.randomSeed = int((base_seed + attempt) & 0x7FFFFFFF)
            params.useRandomCoords = attempt > 0
            if target_confs <= 1:
                ids = [0] if AllChem.EmbedMolecule(canonical_mol, params=params) == 0 else []
            else:
                ids = [int(c) for c in AllChem.EmbedMultipleConfs(canonical_mol, numConfs=target_confs, params=params)]
            if not ids:
                continue
            good = []
            for cid in ids:
                mismatches = core._conformer_stereo_mismatches(canonical_no_h, canonical_mol, cid)
                if mismatches:
                    stereo_fail = True
                else:
                    good.append(cid)
            if good:
                conf_ids = good
                break
        if not conf_ids:
            if stereo_fail:
                return [], "stereo_mismatch"
            if out_of_time:
                return [], "embed_time_budget"
            return [], "embed_failed"

    records = _optimize_conformers(canonical_mol, conf_ids, ff_max_iters=ff_max_iters)
    if not records:
        return [], "ff_or_close_contact_failed"
    return records, None


def _embed_canonical_retry_3d(mol_no_h: Mol, *, ff_max_iters: int = 200) -> Tuple[List[dict], str | None]:
    """Per-molecule 3D geometry retry (relaxed chirality / random coords -> 2D+z-jitter) for same CSP5 model."""
    key = _canonical_key(mol_no_h)
    canonical_no_h = Chem.MolFromSmiles(key)
    if canonical_no_h is None:
        return [], "canonical_parse_failed"
    base_seed = _seed_from_key(key)
    heavy = canonical_no_h.GetNumHeavyAtoms()
    if heavy > 150:
        return [], f"retry_skipped_heavy_gt_150(heavy={heavy})"

    errors: List[str] = []

    # Retry A: ETKDGv3 with random coords & enforceChirality=False (handles impossible bridge stereo / cages)
    try:
        cmol = Chem.AddHs(canonical_no_h)
        params = AllChem.ETKDGv3()
        params.useRandomCoords = True
        params.enforceChirality = False
        params.randomSeed = base_seed
        if hasattr(params, "timeout"):
            params.timeout = 4
        if AllChem.EmbedMolecule(cmol, params=params) == 0:
            recs = _optimize_conformers(cmol, [0], ff_max_iters=ff_max_iters)
            if recs:
                return recs, None
            # Even unoptimized 3D coords may be geometry-valid for non-MMFF elements (e.g. Se/Pd)
            m_raw = _single_conformer_mol(cmol, 0)
            raw_geom_err = _geometry_failure_reason(m_raw)
            if raw_geom_err is None:
                return [{"mol": m_raw, "conformer_id": 0, "energy": None, "energy_method": "ETKDG_raw", "conformer_rank": 0}], None
            errors.append(f"retry_a_geom:{raw_geom_err}")
        else:
            errors.append("retry_a_embed_failed")
    except Exception as exc:
        errors.append(f"retry_a_exc:{type(exc).__name__}:{exc}")

    # Retry B: Deterministic 2D coordinates + tiny z-jitter, ONLY accepted if MMFF/UFF optimizes into 3D
    # (never feed unoptimized planar 2D coords into a 3D PaiNN model).
    try:
        cmol = Chem.AddHs(canonical_no_h)
        cids = core._add_2d_conformers_with_z_jitter(cmol, base_seed, num_conformers=1)
        recs = _optimize_conformers(cmol, cids, ff_max_iters=min(ff_max_iters, 100))
        if recs:
            return recs, None
        errors.append("retry_b_ff_failed")
    except Exception as exc:
        errors.append(f"retry_b_exc:{type(exc).__name__}:{exc}")

    return [], ";".join(errors) if errors else "retry_3d_exhausted"


def _predict_single_artifact_batch(
    artifacts,
    mols_ready: List[Mol],
    smiles_ready: List[str],
    molecule_ids: List[int],
    extra_cols: Dict[str, List[Any]],
    *,
    solvent_id: int,
    batch_size: int,
):
    atom_indices = [_atom_indices_for_nucleus(m, "13C") for m in mols_ready]
    df_pred, failures = core._predict_from_mols_ready(
        mols_ready=mols_ready,
        atom_indices=atom_indices,
        mols_smiles=smiles_ready,
        artifacts=artifacts,
        batch_size=int(batch_size),
        dry_run=False,
        extra_cols=extra_cols,
        solvent_ids_per_mol=_solvent_ids_for(solvent_id, len(mols_ready)),
        molecule_ids_per_mol=molecule_ids,
        **_shift_guard_kwargs("13C"),
    )
    dropped = _guard_dropped_molecule_ids(df_pred)
    if dropped and not df_pred.empty:
        df_pred = df_pred[~df_pred["molecule_id"].astype(int).isin(dropped)].reset_index(drop=True)
    return df_pred, failures, dropped


def _aggregate_conformer_df(
    df_conf,
    *,
    conformer_agg: str,
    temperature_k: float,
) -> Dict[int, Dict[int, Dict[str, float]]]:
    """Vectorized conformer aggregation returning {molecule_id: {atom_index: {...}}}.

    Uses pure NumPy `reduceat` for Boltzmann weighting (exact match to
    `csp5.api._boltzmann_weights`, >1000x faster than pandas per-column groupby on 99 quantiles)
    and isolates missing/non-finite conformer energies strictly per molecule_id.
    """
    if conformer_agg not in ("boltzmann", "median"):
        raise ValueError(f"Unsupported conformer_agg: {conformer_agg!r} (expected 'boltzmann' or 'median')")
    if float(temperature_k) <= 0.0:
        raise ValueError(f"temperature_k must be positive, got {temperature_k!r}")

    out: Dict[int, Dict[int, Dict[str, float]]] = {}
    if df_conf.empty:
        return out

    mol_ids_raw = df_conf["molecule_id"].to_numpy(dtype=np.int64)
    atom_ids_raw = df_conf["atom_index"].to_numpy(dtype=np.int64)
    order = np.lexsort((atom_ids_raw, mol_ids_raw))

    mol_ids = mol_ids_raw[order]
    atom_ids = atom_ids_raw[order]
    shifts = df_conf["shift_ppm"].to_numpy(dtype=np.float64)[order]

    has_q = (
        "shift_q05_ppm" in df_conf.columns
        and "shift_q50_ppm" in df_conf.columns
        and "shift_q95_ppm" in df_conf.columns
    )
    if has_q:
        q05_arr = df_conf["shift_q05_ppm"].to_numpy(dtype=np.float64)[order]
        q50_arr = df_conf["shift_q50_ppm"].to_numpy(dtype=np.float64)[order]
        q95_arr = df_conf["shift_q95_ppm"].to_numpy(dtype=np.float64)[order]
    else:
        q05_arr = q50_arr = q95_arr = None

    # Find contiguous (molecule_id, atom_index) group spans
    n_rows = len(mol_ids)
    change = np.empty(n_rows, dtype=bool)
    change[0] = True
    if n_rows > 1:
        change[1:] = (mol_ids[1:] != mol_ids[:-1]) | (atom_ids[1:] != atom_ids[:-1])
    starts = np.flatnonzero(change)
    ends = np.empty_like(starts)
    ends[:-1] = starts[1:]
    ends[-1] = n_rows
    counts = ends - starts
    g_mids = mol_ids[starts]
    g_aids = atom_ids[starts]

    use_boltz_group = np.zeros(len(starts), dtype=bool)
    energies = None
    if conformer_agg == "boltzmann":
        if "conformer_energy" in df_conf.columns:
            energies = pd.to_numeric(df_conf["conformer_energy"], errors="coerce").to_numpy(
                dtype=np.float64, na_value=np.nan
            )[order]
            row_finite = np.isfinite(energies)
            # Determine molecule-level energy validity (strictly per molecule_id)
            mol_change = np.empty(n_rows, dtype=bool)
            mol_change[0] = True
            if n_rows > 1:
                mol_change[1:] = mol_ids[1:] != mol_ids[:-1]
            m_starts = np.flatnonzero(mol_change)
            m_valid = np.logical_and.reduceat(row_finite, m_starts)
            invalid_mids = [int(mol_ids[m_starts[i]]) for i in range(len(m_starts)) if not m_valid[i]]
            if invalid_mids:
                print(
                    f"[WARN-BOLTZ-FALLBACK] {len(invalid_mids)} molecule(s) missing finite conformer_energy "
                    f"(sample_mids={invalid_mids[:10]}); using per-molecule median fallback.",
                    file=sys.stderr,
                    flush=True,
                )
            invalid_set = set(invalid_mids)
            if invalid_set:
                use_boltz_group = np.array([int(m) not in invalid_set for m in g_mids], dtype=bool)
            else:
                use_boltz_group[:] = True
        else:
            print(
                "[WARN-BOLTZ-FALLBACK] conformer_energy column absent; falling back to median aggregation.",
                file=sys.stderr,
                flush=True,
            )

    # Fast vectorized Boltzmann path for all valid groups simultaneously
    if use_boltz_group.any():
        assert energies is not None
        rt = GAS_CONSTANT_KCAL_PER_MOL_K * float(temperature_k)
        # Mask energies of non-Boltzmann rows to 0.0 solely to avoid NaN in reduceat; their outputs are ignored
        safe_e = np.where(np.isfinite(energies), energies, 0.0)
        g_emin = np.minimum.reduceat(safe_e, starts)
        shifted = safe_e - np.repeat(g_emin, counts)
        raw_w = np.exp(-shifted / rt)
        g_wsum = np.add.reduceat(raw_w, starts)
        weights = raw_w / np.repeat(np.where(g_wsum > 0.0, g_wsum, 1.0), counts)

        b_shift = np.add.reduceat(weights * shifts, starts)
        diff2 = (shifts - np.repeat(b_shift, counts)) ** 2
        b_std = np.sqrt(np.maximum(0.0, np.add.reduceat(weights * diff2, starts)))
        if has_q:
            assert q05_arr is not None and q50_arr is not None and q95_arr is not None
            b_q05 = np.add.reduceat(weights * q05_arr, starts)
            b_q50 = np.add.reduceat(weights * q50_arr, starts)
            b_q95 = np.add.reduceat(weights * q95_arr, starts)

        for gi in np.flatnonzero(use_boltz_group):
            mid = int(g_mids[gi])
            ai = int(g_aids[gi])
            entry: Dict[str, float] = {
                "shift": float(b_shift[gi]),
                "conf_std": float(b_std[gi]),
            }
            if has_q:
                q05_v, q50_v, q95_v = float(b_q05[gi]), float(b_q50[gi]), float(b_q95[gi])
                entry["q_rad"] = max(0.0, 0.5 * (q95_v - q05_v))
                entry["q_max_rad"] = max(0.0, q95_v - q50_v, q50_v - q05_v)
            out.setdefault(mid, {})[ai] = entry

    # Fast NumPy-slice median path for non-Boltzmann / fallback groups
    med_indices = np.flatnonzero(~use_boltz_group)
    for gi in med_indices:
        s0, s1 = int(starts[gi]), int(ends[gi])
        mid = int(g_mids[gi])
        ai = int(g_aids[gi])
        if s1 - s0 == 1:
            entry = {"shift": float(shifts[s0]), "conf_std": 0.0}
            if has_q:
                assert q05_arr is not None and q50_arr is not None and q95_arr is not None
                q05_v, q50_v, q95_v = float(q05_arr[s0]), float(q50_arr[s0]), float(q95_arr[s0])
                entry["q_rad"] = max(0.0, 0.5 * (q95_v - q05_v))
                entry["q_max_rad"] = max(0.0, q95_v - q50_v, q50_v - q05_v)
        else:
            sl = shifts[s0:s1]
            entry = {
                "shift": float(np.median(sl)),
                "conf_std": float(np.std(sl)),
            }
            if has_q:
                assert q05_arr is not None and q50_arr is not None and q95_arr is not None
                q05_v = float(np.median(q05_arr[s0:s1]))
                q50_v = float(np.median(q50_arr[s0:s1]))
                q95_v = float(np.median(q95_arr[s0:s1]))
                entry["q_rad"] = max(0.0, 0.5 * (q95_v - q05_v))
                entry["q_max_rad"] = max(0.0, q95_v - q50_v, q50_v - q05_v)
        out.setdefault(mid, {})[ai] = entry

    return out


def _hybridization_prior_for_carbon(atom, priors: Dict[str, float]) -> float:
    """Chemistry-grounded 13C shift prior from declared prior_c13.json for last-resort fallback."""
    hyb = atom.GetHybridization()
    is_arom = atom.GetIsAromatic()
    nbrs = atom.GetNeighbors()
    bonds = atom.GetBonds()

    # Check double-bonded O/S/N (carbonyl/imine)
    has_double_o = any(
        b.GetBondTypeAsDouble() == 2.0 and b.GetOtherAtom(atom).GetAtomicNum() in (8, 16)
        for b in bonds
    )
    if has_double_o:
        has_het_single = any(
            b.GetBondTypeAsDouble() == 1.0 and b.GetOtherAtom(atom).GetAtomicNum() in (7, 8, 16)
            for b in bonds
        )
        return float(priors["carbonyl_acid_ester_amide" if has_het_single else "carbonyl_ketone_aldehyde"])

    has_triple_n = any(
        b.GetBondTypeAsDouble() == 3.0 and b.GetOtherAtom(atom).GetAtomicNum() == 7
        for b in bonds
    )
    if has_triple_n:
        return float(priors["nitrile_sp"])

    if hyb == Chem.rdchem.HybridizationType.SP:
        return float(priors["alkyne_sp"])

    if is_arom:
        if any(n.GetAtomicNum() in (7, 8, 9, 16) for n in nbrs):
            return float(priors["aromatic_heteroatom_attached"])
        n_h = atom.GetTotalNumHs()
        return float(priors["aromatic_ch" if n_h > 0 else "aromatic_quaternary"])

    if hyb == Chem.rdchem.HybridizationType.SP2:
        if any(b.GetBondTypeAsDouble() == 2.0 and b.GetOtherAtom(atom).GetAtomicNum() == 7 for b in bonds):
            return float(priors["imine_oxime_guanidine"])
        return float(priors["alkene_sp2"])

    # sp3 carbon
    if any(n.GetAtomicNum() == 8 for n in nbrs):
        return float(priors["sp3_oxygen_attached"])
    if any(n.GetAtomicNum() == 7 for n in nbrs):
        return float(priors["sp3_nitrogen_attached"])
    if any(n.GetAtomicNum() in (9, 17, 35, 53) for n in nbrs):
        return float(priors["sp3_halogen_attached"])
    n_h = atom.GetTotalNumHs()
    if n_h >= 3:
        return float(priors["sp3_ch3"])
    if n_h == 2:
        return float(priors["sp3_ch2"])
    if n_h == 1:
        return float(priors["sp3_ch"])
    return float(priors["sp3_quaternary"])


def _prior_fallback_peaks(mol_no_h: Optional[Mol], prior_cfg: Dict[str, Any]) -> List[List[float]]:
    if mol_no_h is None:
        return [[float(p[0]), float(p[1])] for p in prior_cfg["global_fallback_peaks"]]
    c_atoms = [a for a in mol_no_h.GetAtoms() if a.GetAtomicNum() == 6]
    if not c_atoms:
        return [[float(p[0]), float(p[1])] for p in prior_cfg["global_fallback_peaks"]]
    priors = prior_cfg["hybridization_priors"]
    rad = float(prior_cfg["fallback_radius_ppm"])
    shifts = {a.GetIdx(): _hybridization_prior_for_carbon(a, priors) for a in c_atoms}
    radii = {a.GetIdx(): rad for a in c_atoms}
    return aggregate_carbon_peaks(
        mol_no_h,
        shifts,
        radii,
        dedup_symmetry=True,
        protect_amide_rotation=True,
        merge_threshold_ppm=0.0,
        max_peaks=MAX_PEAKS,
    )


def _cap_and_sanitize_peaks(
    peaks: Sequence[Sequence[float]],
    max_peaks: int = MAX_PEAKS,
) -> List[List[float]]:
    cleaned: List[Tuple[float, float]] = []
    for s, r in peaks:
        sf, rf = float(s), float(r)
        if math.isfinite(sf) and math.isfinite(rf):
            cleaned.append(
                (
                    max(-MAX_ABS_PPM, min(MAX_ABS_PPM, sf)),
                    max(0.0, min(MAX_ABS_PPM, rf)),
                )
            )
    if not cleaned:
        raise ValueError("Sanitized peak list became empty")
    cleaned.sort(key=lambda x: x[0])
    while len(cleaned) > max_peaks:
        best_i = min(range(len(cleaned) - 1), key=lambda i: cleaned[i + 1][0] - cleaned[i][0])
        a, b = cleaned[best_i], cleaned[best_i + 1]
        cleaned[best_i : best_i + 2] = [(0.5 * (a[0] + b[0]), max(a[1], b[1]) + 0.5 * abs(b[0] - a[0]))]
    return [[round(s, 4), round(r, 4)] for s, r in cleaned]


def _extract_unique_carbon_fragments(smiles: str) -> Tuple[Optional[List[Tuple[str, Mol]]], str | None]:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None, "invalid_smiles"
    frags = Chem.GetMolFrags(mol, asMols=True, sanitizeFrags=True)
    if not frags:
        return None, "no_fragments"
    unique_frags: List[Tuple[str, Mol]] = []
    seen_keys: set[str] = set()
    for frag in frags:
        has_c = any(a.GetAtomicNum() == 6 for a in frag.GetAtoms())
        if not has_c:
            continue
        key = _canonical_key(frag)
        if key not in seen_keys:
            seen_keys.add(key)
            unique_frags.append((key, frag))
    if not unique_frags:
        return None, "no_carbon"
    return unique_frags, None


def predict_batch(
    rows: List[Dict[str, Any]],
    *,
    cfg: Dict[str, Any],
    prior_cfg: Dict[str, Any],
    artifacts_c,
    artifacts_q=None,
) -> Tuple[Dict[str, List[List[float]]], Dict[str, int]]:
    _pin_deterministic_rng(0)
    solvent_res = resolve_solvent("CDCl3", SOLVENT_VOCAB)
    solvent_id = int(solvent_res.solvent_id)

    num_conformers = int(cfg.get("num_conformers", 1))
    max_embed_tries = int(cfg.get("max_embed_tries", 8))
    ff_max_iters = int(cfg.get("ff_max_iters", 200))
    embed_time_budget_s = float(cfg.get("embed_time_budget_s", 5.0))
    adaptive_conformers = bool(cfg.get("adaptive_conformers", True))
    batch_size = int(cfg.get("batch_size", 64))
    conformer_agg = str(cfg.get("conformer_agg", "median"))
    center_mode = str(cfg.get("center_mode", "csp5"))
    blend_weight = float(cfg.get("blend_weight", 0.5))
    radius_mode = str(cfg.get("radius_mode", "constant"))
    const_radius_ppm = float(cfg.get("const_radius_ppm", 1.8))
    q_scale = float(cfg.get("q_scale", 1.4))
    q_floor_ppm = float(cfg.get("q_floor_ppm", 0.25))
    dedup_symmetry = bool(cfg.get("dedup_symmetry", True))
    protect_amide = bool(cfg.get("protect_amide_rotation", True))
    sym_guard = cfg.get("sym_split_guard_ppm", None)
    if sym_guard is not None:
        sym_guard = float(sym_guard)
    merge_tau = float(cfg.get("merge_threshold_ppm", 0.0))

    stats = {
        "n_inputs": len(rows),
        "n_unique_frags": 0,
        "n_primary_ok": 0,
        "n_retry_3d_ok": 0,
        "n_prior_fallback": 0,
    }

    # Step 1: Parse inputs & collect unique carbon-containing fragments
    row_frags: Dict[str, List[str]] = {}
    row_parse_err: Dict[str, str] = {}
    frag_mol_by_key: Dict[str, Mol] = {}

    for row in rows:
        qid = row["id"]
        smi = row["smiles"]
        frags, err = _extract_unique_carbon_fragments(smi)
        if err is not None or not frags:
            row_parse_err[qid] = err or "parse_failed"
            row_frags[qid] = []
            continue
        keys = []
        for fkey, fmol in frags:
            keys.append(fkey)
            if fkey not in frag_mol_by_key:
                frag_mol_by_key[fkey] = fmol
        row_frags[qid] = keys

    frag_keys = list(frag_mol_by_key.keys())
    stats["n_unique_frags"] = len(frag_keys)

    # Step 2: Embed unique fragments (primary -> logged 3D retry), optionally parallelized via threads
    # (RDKit C++ ETKDG + MMFF/UFF release the GIL; deterministic per-fragment seeds guarantee identical results).
    embed_workers = int(cfg.get("embed_workers", 8))

    def _embed_one(fkey: str) -> Tuple[str, List[dict], str | None, bool, str | None]:
        fmol = frag_mol_by_key[fkey]
        recs, err = _embed_canonical_primary(
            fmol,
            num_conformers=num_conformers,
            max_embed_tries=max_embed_tries,
            ff_max_iters=ff_max_iters,
            time_budget_s=embed_time_budget_s,
            adaptive_conformers=adaptive_conformers,
        )
        if recs:
            return fkey, recs, None, False, None
        retry_log = f"[RETRY-3D] frag={fkey[:60]} primary_err={err}"
        recs2, err2 = _embed_canonical_retry_3d(fmol, ff_max_iters=ff_max_iters)
        if recs2:
            return fkey, recs2, None, True, retry_log
        return fkey, [], f"{err}->{err2}", True, retry_log

    frag_confs: Dict[str, List[dict]] = {}
    frag_embed_err: Dict[str, str] = {}
    if embed_workers > 1 and len(frag_keys) > 1:
        with ThreadPoolExecutor(max_workers=min(embed_workers, len(frag_keys))) as ex:
            embed_results = list(ex.map(_embed_one, frag_keys))
    else:
        embed_results = [_embed_one(k) for k in frag_keys]

    for fkey, recs, err, used_retry, retry_log in embed_results:
        if retry_log:
            print(retry_log, file=sys.stderr, flush=True)
        if recs:
            frag_confs[fkey] = recs
            if used_retry:
                stats["n_retry_3d_ok"] += 1
            else:
                stats["n_primary_ok"] += 1
        else:
            frag_embed_err[fkey] = err or "embed_failed"

    # Step 3: Batched neural inference on all embedded conformers
    frag_peaks: Dict[str, List[List[float]]] = {}
    embedded_keys = [k for k in frag_keys if k in frag_confs]

    if embedded_keys:
        mols_ready: List[Mol] = []
        smiles_ready: List[str] = []
        mol_ids: List[int] = []
        extra_cols: Dict[str, List[Any]] = {
            "conformer_rank": [],
            "conformer_id": [],
            "conformer_energy": [],
            "conformer_energy_method": [],
        }
        rep_mol_by_mid: Dict[int, Mol] = {}
        key_by_mid: Dict[int, str] = {}

        for mid, fkey in enumerate(embedded_keys):
            recs = frag_confs[fkey]
            rep_mol_by_mid[mid] = recs[0]["mol"]
            key_by_mid[mid] = fkey
            for rec in recs:
                mols_ready.append(rec["mol"])
                smiles_ready.append(fkey)
                mol_ids.append(mid)
                extra_cols["conformer_rank"].append(rec.get("conformer_rank"))
                extra_cols["conformer_id"].append(rec.get("conformer_id"))
                extra_cols["conformer_energy"].append(rec.get("energy"))
                extra_cols["conformer_energy_method"].append(rec.get("energy_method"))

        df_c, fails_c, drop_c = _predict_single_artifact_batch(
            artifacts_c,
            mols_ready,
            smiles_ready,
            mol_ids,
            extra_cols,
            solvent_id=solvent_id,
            batch_size=batch_size,
        )
        agg_c = _aggregate_conformer_df(
            df_c, conformer_agg=conformer_agg, temperature_k=DEFAULT_BOLTZMANN_TEMPERATURE_K
        )

        agg_q: Dict[int, Dict[int, Dict[str, float]]] = {}
        if artifacts_q is not None:
            df_q, fails_q, drop_q = _predict_single_artifact_batch(
                artifacts_q,
                mols_ready,
                smiles_ready,
                mol_ids,
                extra_cols,
                solvent_id=solvent_id,
                batch_size=batch_size,
            )
            agg_q = _aggregate_conformer_df(
                df_q, conformer_agg=conformer_agg, temperature_k=DEFAULT_BOLTZMANN_TEMPERATURE_K
            )

        for mid, fkey in key_by_mid.items():
            atoms_c = agg_c.get(mid)
            atoms_q = agg_q.get(mid) if artifacts_q is not None else None
            if not atoms_c:
                frag_embed_err[fkey] = "neural_guard_dropped"
                continue
            if artifacts_q is not None and not atoms_q:
                # If CSP5q dropped but CSP5-13C succeeded, fall back to constant radius on CSP5-13C and log to stderr
                print(
                    f"[WARN-Q-FALLBACK] frag={fkey[:60]} csp5q dropped; using const_radius_ppm={const_radius_ppm}",
                    file=sys.stderr,
                    flush=True,
                )

            shifts: Dict[int, float] = {}
            radii: Dict[int, float] = {}
            for ai, info_c in atoms_c.items():
                sc = info_c["shift"]
                if center_mode == "csp5" or atoms_q is None or ai not in atoms_q:
                    s_val = sc
                elif center_mode == "csp5q":
                    s_val = atoms_q[ai]["shift"]
                elif center_mode == "blend":
                    s_val = blend_weight * sc + (1.0 - blend_weight) * atoms_q[ai]["shift"]
                else:
                    raise ValueError(f"Unknown center_mode: {center_mode}")

                if radius_mode == "constant" or atoms_q is None or ai not in atoms_q:
                    r_val = const_radius_ppm
                elif radius_mode == "csp5q_half_q90":
                    r_val = max(q_floor_ppm, q_scale * atoms_q[ai]["q_rad"])
                elif radius_mode == "csp5q_max_q90":
                    r_val = max(q_floor_ppm, q_scale * atoms_q[ai]["q_max_rad"])
                else:
                    raise ValueError(f"Unknown radius_mode: {radius_mode}")

                shifts[ai] = s_val
                radii[ai] = r_val

            frag_peaks[fkey] = aggregate_carbon_peaks(
                rep_mol_by_mid[mid],
                shifts,
                radii,
                dedup_symmetry=dedup_symmetry,
                protect_amide_rotation=protect_amide,
                sym_split_guard_ppm=sym_guard,
                merge_threshold_ppm=merge_tau,
                max_peaks=MAX_PEAKS,
            )

    # Step 4: Formal declared prior fallback ONLY for unresolved fragments / parse errors (logged to stderr)
    for fkey in frag_keys:
        if fkey not in frag_peaks:
            reason = frag_embed_err.get(fkey, "unknown_failure")
            print(
                f"[FALLBACK-PRIOR] frag={fkey[:60]} reason={reason}",
                file=sys.stderr,
                flush=True,
            )
            frag_peaks[fkey] = _prior_fallback_peaks(frag_mol_by_key.get(fkey), prior_cfg)
            stats["n_prior_fallback"] += 1

    # Step 5: Assemble exact per-ID output covering 100% of inputs
    predictions: Dict[str, List[List[float]]] = {}
    for row in rows:
        qid = row["id"]
        if qid in row_parse_err:
            print(
                f"[FALLBACK-PRIOR] id={qid} reason={row_parse_err[qid]}",
                file=sys.stderr,
                flush=True,
            )
            predictions[qid] = _cap_and_sanitize_peaks(_prior_fallback_peaks(None, prior_cfg))
            stats["n_prior_fallback"] += 1
            continue

        combined: List[List[float]] = []
        for fkey in row_frags[qid]:
            combined.extend(frag_peaks[fkey])
        if len(row_frags[qid]) > 1 and merge_tau > 0.0:
            merged_pairs = merge_close_peaks([(p[0], p[1]) for p in combined], merge_tau)
            predictions[qid] = _cap_and_sanitize_peaks(merged_pairs, max_peaks=MAX_PEAKS)
        else:
            predictions[qid] = _cap_and_sanitize_peaks(combined, max_peaks=MAX_PEAKS)

    return predictions, stats


def _load_inputs(inputs_path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    with inputs_path.open("r", encoding="utf-8-sig") as fh:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"Line {lineno}: input row must be JSON object")
            qid = obj.get("id")
            smi = obj.get("smiles")
            if not isinstance(qid, str) or not qid or qid in seen_ids:
                raise ValueError(f"Line {lineno}: invalid or duplicate id={qid!r}")
            if not isinstance(smi, str):
                raise ValueError(f"Line {lineno}: smiles must be string for id={qid!r}")
            seen_ids.add(qid)
            rows.append(obj)
    if not rows:
        raise ValueError(f"Empty input file: {inputs_path}")
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    t_start = time.perf_counter()
    _pin_deterministic_rng(0)
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--task", help="Path to injected instruction.md")
    source.add_argument("--inputs", help="Direct JSONL inputs path for local testing")
    parser.add_argument("--output", default="/root/code/predictions.json")
    parser.add_argument("--solution-dir", default=str(Path(__file__).resolve().parent))
    args = parser.parse_args(argv)

    sol_dir = Path(args.solution_dir).resolve()
    cfg_path = _require_regular_file(sol_dir / "config.json", "config.json")
    prior_path = _require_regular_file(sol_dir / "prior_c13.json", "prior_c13.json")

    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    prior_cfg = json.loads(prior_path.read_text(encoding="utf-8"))

    # Pin thread budget explicitly
    num_threads = int(cfg.get("torch_num_threads", 16))
    if num_threads > 0:
        torch.set_num_threads(num_threads)

    device = str(cfg.get("device", "cpu"))
    preproc_path = sol_dir / cfg["preprocessor_relpath"]
    csp5_path = sol_dir / cfg["csp5_weights_relpath"]

    # Hard fail immediately if any declared model weight fails to load
    artifacts_c = _load_local_csp5_artifacts(csp5_path, preproc_path, device=device)
    artifacts_q = None
    if bool(cfg.get("use_csp5q", False)):
        csp5q_path = sol_dir / cfg["csp5q_weights_relpath"]
        artifacts_q = _load_local_csp5_artifacts(csp5q_path, preproc_path, device=device)

    t_loaded = time.perf_counter() - t_start
    print(
        f"Loaded CSP5 assets in {t_loaded:.2f}s (device={device}, use_csp5q={artifacts_q is not None})",
        file=sys.stderr,
        flush=True,
    )

    if args.task:
        task_path = Path(args.task)
        if task_path.name != "instruction.md" or not task_path.is_file():
            raise ValueError(f"--task must point to existing instruction.md, got {task_path}")
        inputs_path = task_path.parent / "environment" / "data" / "test_inputs.jsonl"
        if not inputs_path.is_file():
            sample_path = task_path.parent / "environment" / "data" / "sample_inputs.jsonl"
            if sample_path.is_file():
                inputs_path = sample_path
            else:
                raise FileNotFoundError(f"Missing test_inputs.jsonl at {inputs_path}")
    else:
        inputs_path = Path(args.inputs)
        if not inputs_path.is_file():
            raise FileNotFoundError(f"Missing inputs file: {inputs_path}")

    rows = _load_inputs(inputs_path)
    predictions, stats = predict_batch(
        rows,
        cfg=cfg,
        prior_cfg=prior_cfg,
        artifacts_c=artifacts_c,
        artifacts_q=artifacts_q,
    )

    payload_text = json.dumps(predictions, allow_nan=False, separators=(",", ":")) + "\n"
    payload_bytes = payload_text.encode("utf-8")
    if len(payload_bytes) > MAX_OUTPUT_BYTES:
        raise ValueError(f"Output exceeds 10 MiB limit: {len(payload_bytes)} bytes")

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(output_path.name + ".tmp")
    with tmp_path.open("wb") as fh:
        fh.write(payload_bytes)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, output_path)

    elapsed = time.perf_counter() - t_start
    print(
        f"predicted {len(predictions)} molecules in {elapsed:.2f}s "
        f"(frags={stats['n_unique_frags']}, primary={stats['n_primary_ok']}, "
        f"retry3d={stats['n_retry_3d_ok']}, prior_fb={stats['n_prior_fallback']}) -> {output_path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
