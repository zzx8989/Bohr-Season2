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

try:
    import gnn2d_c13
except ImportError:
    gnn2d_c13 = None

try:
    import hose_c13
except ImportError:
    hose_c13 = None

CSP5_KNOWN_ELEMENTS = frozenset({"H", "C", "N", "O", "F", "Si", "P", "S", "Cl", "Br", "I"})

RDLogger.DisableLog("rdApp.*")

MAX_OUTPUT_BYTES = 10 * 1024 * 1024
MAX_ABS_PPM = 1_000_000.0
MAX_PEAKS = 256
SHIFT_MIN_PPM = -50.0
SHIFT_MAX_PPM = 300.0
ATOM_GUARD_MIN_PPM = -30.0
ATOM_GUARD_MAX_PPM = 260.0
MAX_VALID_Q_RAD_PPM = 40.0
WIDE_PASS_RANGE = (-1e38, 1e38)
ATOM_GUARD_FALLBACK_RADIUS_PPM = 12.0


def _resolve_device(device: str) -> str:
    """Resolve explicit device ('auto', 'cpu', or 'cuda').

    - 'auto': returns 'cuda' iff torch.cuda.is_available() else 'cpu'.
    - 'cuda': requires CUDA and raises RuntimeError if unavailable (never silent fallback).
    - 'cpu': returns 'cpu'.
    """
    dev = str(device).strip().lower()
    if dev == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if dev == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("Configured device='cuda' but CUDA is unavailable; refusing silent CPU fallback.")
        return "cuda"
    if dev == "cpu":
        return "cpu"
    raise ValueError(f"Unsupported explicit device setting: {device!r} (use 'auto', 'cpu', or 'cuda')")


def _resolve_temperature_k(row: Dict[str, Any], default_k: float = DEFAULT_BOLTZMANN_TEMPERATURE_K) -> float:
    raw = row.get("temperature_K")
    if raw is None or isinstance(raw, bool):
        return float(default_k)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return float(default_k)
    if math.isfinite(val) and 50.0 <= val <= 1000.0:
        return round(val, 2)
    return float(default_k)


def _effective_num_conformers_v2(mol_no_h: Mol, requested: int, adaptive: bool = True) -> int:
    """Ring-aware conformer budget: flexible non-aromatic rings (size >= 5) get multi-conformer sampling."""
    if requested <= 1:
        return 1
    if not adaptive:
        return int(requested)
    try:
        heavy = int(mol_no_h.GetNumHeavyAtoms())
        rot = int(Lipinski.NumRotatableBonds(mol_no_h))
        ri = mol_no_h.GetRingInfo()
        has_flex_ring = any(
            len(ring) >= 5 and any(not mol_no_h.GetAtomWithIdx(i).GetIsAromatic() for i in ring)
            for ring in ri.AtomRings()
        )
    except Exception:
        return int(requested)

    if rot <= 0:
        if not has_flex_ring:
            return 1
        return min(int(requested), 8 if heavy < 60 else 5)
    if heavy >= 80:
        return min(int(requested), 5)
    if rot <= 2 and not has_flex_ring:
        return min(int(requested), 5)
    if heavy >= 60:
        return min(int(requested), 10)
    return int(requested)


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

    resolved_device = _resolve_device(device)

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


def _optimize_conformers(
    mol: Mol,
    conf_ids: Sequence[int],
    ff_max_iters: int,
    mmff_variant: str = "MMFF94",
    allow_unoptimized_fallback: bool = False,
) -> List[dict]:
    variant = str(mmff_variant or "MMFF94")
    mmff_has = AllChem.MMFFHasAllMoleculeParams(mol)
    mmff_props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant=variant) if mmff_has else None
    uff_has = AllChem.UFFHasAllMoleculeParams(mol) if hasattr(AllChem, "UFFHasAllMoleculeParams") else True

    valid_conf_ids = {int(c.GetId()) for c in mol.GetConformers()}
    records: List[dict] = []
    for cid in conf_ids:
        cid_i = int(cid)
        if cid_i < 0 or cid_i not in valid_conf_ids:
            continue
        energy = None
        method = None
        optimized = False
        if mmff_has and mmff_props is not None:
            try:
                status = AllChem.MMFFOptimizeMolecule(
                    mol, mmffVariant=variant, maxIters=int(ff_max_iters), confId=cid_i
                )
            except Exception:
                status = -1
            if status in (0, 1):
                try:
                    ff = AllChem.MMFFGetMoleculeForceField(mol, mmff_props, confId=cid_i)
                    e_val = float(ff.CalcEnergy())
                    energy = e_val if math.isfinite(e_val) else None
                except Exception:
                    energy = None
                method = variant
                optimized = True

        if not optimized and uff_has:
            try:
                status = AllChem.UFFOptimizeMolecule(mol, maxIters=int(ff_max_iters), confId=cid_i)
            except Exception:
                status = -1
            if status in (0, 1):
                try:
                    ff = AllChem.UFFGetMoleculeForceField(mol, confId=cid_i)
                    e_val = float(ff.CalcEnergy())
                    energy = e_val if math.isfinite(e_val) else None
                except Exception:
                    energy = None
                method = "UFF"
                optimized = True

        if optimized:
            m_single = _single_conformer_mol(mol, cid_i)
            if _geometry_failure_reason(m_single) is None:
                records.append(
                    {
                        "mol": m_single,
                        "conformer_id": cid_i,
                        "energy": energy,
                        "energy_method": method,
                    }
                )

    if not records and allow_unoptimized_fallback:
        for cid in conf_ids:
            cid_i = int(cid)
            if cid_i < 0 or cid_i not in valid_conf_ids:
                continue
            m_single = _single_conformer_mol(mol, cid_i)
            if _geometry_failure_reason(m_single) is None:
                records.append(
                    {
                        "mol": m_single,
                        "conformer_id": cid_i,
                        "energy": None,
                        "energy_method": "ETKDG_raw",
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
    prune_rms_thresh: float = 0.25,
    mmff_variant: str = "MMFF94",
) -> Tuple[List[dict], str | None]:
    """Fast O(N) canonical 3D embedding without exponential explicit-H GetSubstructMatch."""
    key = _canonical_key(mol_no_h)
    canonical_no_h = Chem.MolFromSmiles(key)
    if canonical_no_h is None:
        return [], "canonical_parse_failed"
    canonical_mol = Chem.AddHs(canonical_no_h)
    base_seed = _seed_from_key(key)
    target_confs = _effective_num_conformers_v2(
        canonical_no_h, requested=int(num_conformers), adaptive=bool(adaptive_conformers)
    )

    conf_ids: List[int] = []
    used_2d_fallback = bool(core._should_use_2d_coords_fallback(canonical_no_h))
    if used_2d_fallback:
        conf_ids = core._add_2d_conformers_with_z_jitter(canonical_mol, base_seed, num_conformers=target_confs)
    else:
        params = AllChem.ETKDGv3()
        if hasattr(params, "timeout"):
            params.timeout = 5
        if hasattr(params, "useSmallRingTorsions"):
            params.useSmallRingTorsions = True
        if hasattr(params, "useMacrocycleTorsions"):
            params.useMacrocycleTorsions = True
        if target_confs > 1 and prune_rms_thresh > 0.0:
            params.pruneRmsThresh = float(prune_rms_thresh)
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
                ids = [
                    int(c)
                    for c in AllChem.EmbedMultipleConfs(canonical_mol, numConfs=target_confs, params=params)
                    if int(c) >= 0
                ]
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

    records = _optimize_conformers(
        canonical_mol,
        conf_ids,
        ff_max_iters=ff_max_iters,
        mmff_variant=mmff_variant,
        allow_unoptimized_fallback=not used_2d_fallback,
    )
    if not records:
        return [], "ff_or_close_contact_failed"
    return records, None


def _embed_canonical_retry_3d(
    mol_no_h: Mol,
    *,
    ff_max_iters: int = 200,
    mmff_variant: str = "MMFF94",
) -> Tuple[List[dict], str | None]:
    """Per-molecule 3D geometry retry preserving chirality first, then relaxing only as last resort."""
    key = _canonical_key(mol_no_h)
    canonical_no_h = Chem.MolFromSmiles(key)
    if canonical_no_h is None:
        return [], "canonical_parse_failed"
    base_seed = _seed_from_key(key)
    heavy = canonical_no_h.GetNumHeavyAtoms()
    if heavy > 150:
        return [], f"retry_skipped_heavy_gt_150(heavy={heavy})"

    errors: List[str] = []

    # Stage 1: ETKDGv3 random coords keeping enforceChirality=True + ring/macrocycle torsions
    try:
        cmol = Chem.AddHs(canonical_no_h)
        params = AllChem.ETKDGv3()
        params.useRandomCoords = True
        params.enforceChirality = True
        if hasattr(params, "useSmallRingTorsions"):
            params.useSmallRingTorsions = True
        if hasattr(params, "useMacrocycleTorsions"):
            params.useMacrocycleTorsions = True
        if hasattr(params, "maxIterations"):
            params.maxIterations = 2000
        params.randomSeed = base_seed
        if hasattr(params, "timeout"):
            params.timeout = 4
        if AllChem.EmbedMolecule(cmol, params=params) == 0:
            recs = _optimize_conformers(cmol, [0], ff_max_iters=ff_max_iters, mmff_variant=mmff_variant)
            if recs:
                return recs, None
            m_raw = _single_conformer_mol(cmol, 0)
            raw_geom_err = _geometry_failure_reason(m_raw)
            if raw_geom_err is None:
                return [{"mol": m_raw, "conformer_id": 0, "energy": None, "energy_method": "ETKDG_raw", "conformer_rank": 0}], None
            errors.append(f"retry_s1_geom:{raw_geom_err}")
        else:
            errors.append("retry_s1_embed_failed")
    except Exception as exc:
        errors.append(f"retry_s1_exc:{type(exc).__name__}:{exc}")

    # Stage 2: Relax chirality ONLY if Stage 1 failed (impossible bridge stereo / cages)
    try:
        cmol = Chem.AddHs(canonical_no_h)
        params = AllChem.ETKDGv3()
        params.useRandomCoords = True
        params.enforceChirality = False
        params.randomSeed = base_seed
        if hasattr(params, "timeout"):
            params.timeout = 4
        if AllChem.EmbedMolecule(cmol, params=params) == 0:
            print(f"[RETRY-3D-RELAX-CHIRAL] frag={key[:60]}", file=sys.stderr, flush=True)
            recs = _optimize_conformers(cmol, [0], ff_max_iters=ff_max_iters, mmff_variant=mmff_variant)
            if recs:
                return recs, None
            m_raw = _single_conformer_mol(cmol, 0)
            raw_geom_err = _geometry_failure_reason(m_raw)
            if raw_geom_err is None:
                return [{"mol": m_raw, "conformer_id": 0, "energy": None, "energy_method": "ETKDG_raw", "conformer_rank": 0}], None
            errors.append(f"retry_s2_geom:{raw_geom_err}")
        else:
            errors.append("retry_s2_embed_failed")
    except Exception as exc:
        errors.append(f"retry_s2_exc:{type(exc).__name__}:{exc}")

    # Stage 3: Deterministic 2D coordinates + tiny z-jitter, ONLY accepted if MMFF/UFF optimizes into 3D
    try:
        cmol = Chem.AddHs(canonical_no_h)
        cids = core._add_2d_conformers_with_z_jitter(cmol, base_seed, num_conformers=1)
        recs = _optimize_conformers(
            cmol, cids, ff_max_iters=min(ff_max_iters, 100), mmff_variant=mmff_variant
        )
        if recs:
            return recs, None
        errors.append("retry_s3_ff_failed")
    except Exception as exc:
        errors.append(f"retry_s3_exc:{type(exc).__name__}:{exc}")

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
    guard_kwargs = _shift_guard_kwargs("13C")
    # Bypass whole-molecule dropping for shift outliers; per-atom guarding runs after aggregation.
    guard_kwargs["shift_ppm_range"] = WIDE_PASS_RANGE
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
        **guard_kwargs,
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

    # Filter out-of-range/non-finite per-conformer shifts strictly per atom so one blowing-up
    # conformer cannot poison the Boltzmann/median aggregate of valid conformers.
    valid_shift = np.isfinite(shifts) & (shifts >= ATOM_GUARD_MIN_PPM) & (shifts <= ATOM_GUARD_MAX_PPM)
    g_valid_cnt = np.add.reduceat(valid_shift.astype(np.int64), starts)

    # Fast vectorized Boltzmann path for all valid groups simultaneously
    if use_boltz_group.any():
        assert energies is not None
        rt = GAS_CONSTANT_KCAL_PER_MOL_K * float(temperature_k)
        # Mask energies of non-Boltzmann rows to 0.0 solely to avoid NaN in reduceat; their outputs are ignored
        safe_e = np.where(np.isfinite(energies), energies, 0.0)
        safe_shifts = np.where(valid_shift, shifts, 0.0)
        g_emin = np.minimum.reduceat(safe_e, starts)
        shifted = safe_e - np.repeat(g_emin, counts)
        raw_w = np.exp(-shifted / rt)
        raw_w = np.where(valid_shift, raw_w, 0.0)
        g_wsum = np.add.reduceat(raw_w, starts)
        weights = raw_w / np.repeat(np.where(g_wsum > 0.0, g_wsum, 1.0), counts)

        b_shift = np.add.reduceat(weights * safe_shifts, starts)
        diff2 = (safe_shifts - np.repeat(b_shift, counts)) ** 2
        b_std = np.sqrt(np.maximum(0.0, np.add.reduceat(weights * diff2, starts)))
        if has_q:
            assert q05_arr is not None and q50_arr is not None and q95_arr is not None
            safe_q05 = np.where(valid_shift & np.isfinite(q05_arr), q05_arr, 0.0)
            safe_q50 = np.where(valid_shift & np.isfinite(q50_arr), q50_arr, 0.0)
            safe_q95 = np.where(valid_shift & np.isfinite(q95_arr), q95_arr, 0.0)
            b_q05 = np.add.reduceat(weights * safe_q05, starts)
            b_q50 = np.add.reduceat(weights * safe_q50, starts)
            b_q95 = np.add.reduceat(weights * safe_q95, starts)

        for gi in np.flatnonzero(use_boltz_group):
            mid = int(g_mids[gi])
            ai = int(g_aids[gi])
            if float(g_wsum[gi]) <= 0.0 or int(g_valid_cnt[gi]) * 2 < int(counts[gi]):
                out.setdefault(mid, {})[ai] = {"shift": float("nan"), "conf_std": 0.0}
                continue
            entry: Dict[str, float] = {
                "shift": float(b_shift[gi]),
                "conf_std": float(b_std[gi]),
            }
            if has_q:
                q05_v, q50_v, q95_v = float(b_q05[gi]), float(b_q50[gi]), float(b_q95[gi])
                q_rad = max(0.0, 0.5 * (q95_v - q05_v))
                q_max_rad = max(0.0, q95_v - q50_v, q50_v - q05_v)
                entry["q_rad"] = q_rad if (math.isfinite(q_rad) and q_rad <= MAX_VALID_Q_RAD_PPM) else float("nan")
                entry["q_max_rad"] = q_max_rad if (math.isfinite(q_max_rad) and q_max_rad <= MAX_VALID_Q_RAD_PPM) else float("nan")
            out.setdefault(mid, {})[ai] = entry

    # Fast NumPy-slice median path for non-Boltzmann / fallback groups
    med_indices = np.flatnonzero(~use_boltz_group)
    for gi in med_indices:
        s0, s1 = int(starts[gi]), int(ends[gi])
        mid = int(g_mids[gi])
        ai = int(g_aids[gi])
        vmask = valid_shift[s0:s1]
        sl_v = shifts[s0:s1][vmask]
        if len(sl_v) == 0 or len(sl_v) * 2 < int(counts[gi]):
            out.setdefault(mid, {})[ai] = {"shift": float("nan"), "conf_std": 0.0}
            continue
        if len(sl_v) == 1:
            entry = {"shift": float(sl_v[0]), "conf_std": 0.0}
            if has_q:
                assert q05_arr is not None and q50_arr is not None and q95_arr is not None
                q05_v = float(q05_arr[s0:s1][vmask][0])
                q50_v = float(q50_arr[s0:s1][vmask][0])
                q95_v = float(q95_arr[s0:s1][vmask][0])
                q_rad = max(0.0, 0.5 * (q95_v - q05_v))
                q_max_rad = max(0.0, q95_v - q50_v, q50_v - q05_v)
                entry["q_rad"] = q_rad if (math.isfinite(q_rad) and q_rad <= MAX_VALID_Q_RAD_PPM) else float("nan")
                entry["q_max_rad"] = q_max_rad if (math.isfinite(q_max_rad) and q_max_rad <= MAX_VALID_Q_RAD_PPM) else float("nan")
        else:
            entry = {
                "shift": float(np.median(sl_v)),
                "conf_std": float(np.std(sl_v)),
            }
            if has_q:
                assert q05_arr is not None and q50_arr is not None and q95_arr is not None
                q05_v = float(np.median(q05_arr[s0:s1][vmask]))
                q50_v = float(np.median(q50_arr[s0:s1][vmask]))
                q95_v = float(np.median(q95_arr[s0:s1][vmask]))
                q_rad = max(0.0, 0.5 * (q95_v - q05_v))
                q_max_rad = max(0.0, q95_v - q50_v, q50_v - q05_v)
                entry["q_rad"] = q_rad if (math.isfinite(q_rad) and q_rad <= MAX_VALID_Q_RAD_PPM) else float("nan")
                entry["q_max_rad"] = q_max_rad if (math.isfinite(q_max_rad) and q_max_rad <= MAX_VALID_Q_RAD_PPM) else float("nan")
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


def _is_valid_shift(val: float) -> bool:
    return math.isfinite(val) and ATOM_GUARD_MIN_PPM <= val <= ATOM_GUARD_MAX_PPM


def _compute_atom_topology_distances(mol_no_h: Mol) -> Tuple[Dict[int, int], Dict[int, int]]:
    """Compute per-carbon shortest graph distance to nearest non-CSP5 element and nearest formal charge."""
    c_atoms = [a.GetIdx() for a in mol_no_h.GetAtoms() if a.GetAtomicNum() == 6]
    unk_idx = [a.GetIdx() for a in mol_no_h.GetAtoms() if a.GetSymbol() not in CSP5_KNOWN_ELEMENTS]
    chg_idx = [a.GetIdx() for a in mol_no_h.GetAtoms() if a.GetFormalCharge() != 0]
    if not unk_idx and not chg_idx:
        return {ci: 99 for ci in c_atoms}, {ci: 99 for ci in c_atoms}
    dmat = Chem.GetDistanceMatrix(mol_no_h)
    dist_unk = {ci: int(min((dmat[ci, u] for u in unk_idx), default=99)) for ci in c_atoms}
    dist_chg = {ci: int(min((dmat[ci, u] for u in chg_idx), default=99)) for ci in c_atoms}
    return dist_unk, dist_chg


def _eval_calibrator_radius(feat: Sequence[float], calibrator: Dict[str, Any]) -> float:
    bias = float(calibrator["bias"])
    weights = calibrator["weights"]
    raw = bias + sum(float(x) * float(w) for x, w in zip(feat, weights))
    r_min = float(calibrator.get("r_min", 0.08))
    r_max = float(calibrator.get("r_max", 18.0))
    return max(r_min, min(r_max, raw))


def _merge_and_guard_atom_predictions(
    mol: Mol,
    atoms_c: Dict[int, Dict[str, float]],
    atoms_q: Optional[Dict[int, Dict[str, float]]],
    *,
    prior_cfg: Dict[str, Any],
    center_mode: str,
    blend_weight: float,
    radius_mode: str,
    q_scale: float,
    q_floor_ppm: float,
    const_radius_ppm: float,
    atoms_c_ft: Optional[Dict[int, Dict[str, float]]] = None,
    atoms_q_ft: Optional[Dict[int, Dict[str, float]]] = None,
    ft_blend_weight: float = 0.0,
    atoms_gnn: Optional[Dict[int, Dict[str, float]]] = None,
    atoms_hose: Optional[Dict[int, Dict[str, float]]] = None,
    dist_unk: Optional[Dict[int, int]] = None,
    dist_chg: Optional[Dict[int, int]] = None,
    is_retry_or_raw: bool = False,
    gnn_routing: Optional[Dict[str, float]] = None,
    calibrator: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[int, float], Dict[int, float], int]:
    """Combine 3D CSP5/CSP5q (+ optional FT) and 2D ChemNMR2DNet with atom-local routing & guarding."""
    shifts: Dict[int, float] = {}
    radii: Dict[int, float] = {}
    n_repaired = 0
    priors = prior_cfg["hybridization_priors"]
    rcfg = gnn_routing or {}
    w_base = float(rcfg.get("w_base", 0.0))
    w_unk_d1 = float(rcfg.get("w_unk_d1", 1.0))
    w_unk_d2 = float(rcfg.get("w_unk_d2", 0.85))
    w_unk_d3 = float(rcfg.get("w_unk_d3", 0.30))
    w_unk_far = float(rcfg.get("w_unk_far", 0.0))
    w_chg_d01 = float(rcfg.get("w_chg_d01", 0.0))
    w_raw = float(rcfg.get("w_raw", 0.35))

    # Iterate over all carbon atoms present in 3D or 2D predictions
    c_keys = sorted(set(atoms_c.keys()) | (set(atoms_gnn.keys()) if atoms_gnn else set()))
    if not c_keys:
        c_keys = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() == 6]

    for ai in c_keys:
        def _valid_shift(d: Optional[Dict[int, Dict[str, float]]]) -> Optional[float]:
            if d is None or ai not in d:
                return None
            v = float(d[ai].get("shift", float("nan")))
            return v if _is_valid_shift(v) else None

        sc0 = _valid_shift(atoms_c)
        sq0 = _valid_shift(atoms_q)
        sc1 = _valid_shift(atoms_c_ft) if ft_blend_weight > 0.0 else None
        sq1 = _valid_shift(atoms_q_ft) if ft_blend_weight > 0.0 else None

        def _mix_ft(v0: Optional[float], v1: Optional[float]) -> Optional[float]:
            if v0 is not None and v1 is not None:
                return (1.0 - ft_blend_weight) * v0 + ft_blend_weight * v1
            if v1 is not None and ft_blend_weight >= 1.0:
                return v1
            return v0 if v0 is not None else v1

        sc = _mix_ft(sc0, sc1)
        sq = _mix_ft(sq0, sq1)
        sc_ok = sc is not None
        sq_ok = sq is not None

        if center_mode == "csp5":
            s_3d = sc if sc_ok else (sq if sq_ok else None)
        elif center_mode == "csp5q":
            s_3d = sq if sq_ok else (sc if sc_ok else None)
        elif center_mode == "blend":
            if sc_ok and sq_ok:
                s_3d = blend_weight * sc + (1.0 - blend_weight) * sq
            elif sc_ok:
                s_3d = sc
            elif sq_ok:
                s_3d = sq
            else:
                s_3d = None
        else:
            raise ValueError(f"Unknown center_mode: {center_mode}")

        g_info = atoms_gnn.get(ai, {}) if atoms_gnn is not None else {}
        sg_raw = float(g_info.get("shift", float("nan")))
        s_2d = sg_raw if _is_valid_shift(sg_raw) else None
        g_rad = float(g_info.get("radius", 1.2))
        if not math.isfinite(g_rad):
            g_rad = 1.2
        g_fstd = float(g_info.get("fold_std", 0.0))
        if not math.isfinite(g_fstd):
            g_fstd = 0.0

        du = dist_unk.get(ai, 99) if dist_unk is not None else 99
        dc = dist_chg.get(ai, 99) if dist_chg is not None else 99

        wg = w_base
        if du < 99:
            if du <= 1:
                wg = max(wg, w_unk_d1)
            elif du == 2:
                wg = max(wg, w_unk_d2)
            elif du == 3:
                wg = max(wg, w_unk_d3)
            else:
                wg = max(wg, w_unk_far)
        if dc <= 1:
            wg = max(wg, w_chg_d01)
        if is_retry_or_raw:
            wg = max(wg, w_raw)

        csp5_repaired = False
        if s_3d is not None and s_2d is not None:
            s_val = (1.0 - wg) * s_3d + wg * s_2d
            fam_diff = abs(s_3d - s_2d)
        elif s_2d is not None:
            s_val = s_2d
            csp5_repaired = True
            fam_diff = 3.0
            n_repaired += 1
        elif s_3d is not None:
            s_val = s_3d
            fam_diff = 2.0
        else:
            s_val = None
            fam_diff = 10.0

        if s_val is None or not _is_valid_shift(s_val):
            atom = mol.GetAtomWithIdx(int(ai))
            s_val = _hybridization_prior_for_carbon(atom, priors)
            r_val = float(ATOM_GUARD_FALLBACK_RADIUS_PPM)
            n_repaired += 1
        else:
            q_src = atoms_q_ft if (ft_blend_weight >= 0.5 and atoms_q_ft is not None and ai in atoms_q_ft) else atoms_q
            q_info = q_src.get(ai, {}) if q_src is not None else {}
            q_rad_raw = float(q_info.get("q_rad", float("nan")))
            q_max_raw = float(q_info.get("q_max_rad", float("nan")))
            q_rad_eff = q_rad_raw if math.isfinite(q_rad_raw) else g_rad
            q_max_eff = q_max_raw if math.isfinite(q_max_raw) else q_rad_eff
            q_skew = max(0.0, 2.0 * (q_max_eff - q_rad_eff))
            conf_std = float(atoms_c.get(ai, {}).get("conf_std", 0.0))
            if not math.isfinite(conf_std):
                conf_std = 0.0

            if radius_mode == "pinball_calibrator" and calibrator is not None:
                h_info = atoms_hose.get(ai, {}) if atoms_hose is not None else {}
                lc2 = float(h_info.get("log_cdcl3_c2", 0.0))
                lc3 = float(h_info.get("log_cdcl3_c3", 0.0))
                hiqr = float(h_info.get("hose_iqr", 4.0))
                feat = [
                    min(15.0, max(0.0, q_rad_eff)),
                    min(15.0, max(0.0, q_skew)),
                    min(15.0, max(0.0, g_rad)),
                    min(10.0, max(0.0, conf_std)),
                    min(25.0, max(0.0, fam_diff)),
                    min(15.0, max(0.0, g_fstd)),
                    1.0 / (1.0 + lc2),
                    1.0 / (1.0 + lc3),
                    min(12.0, max(0.0, hiqr)),
                    1.0 if 50.0 <= s_val < 100.0 else 0.0,
                    1.0 if 100.0 <= s_val < 155.0 else 0.0,
                    1.0 if s_val >= 155.0 else 0.0,
                    1.0 if du <= 2 else 0.0,
                    1.0 if dc <= 1 else 0.0,
                    1.0 if is_retry_or_raw else 0.0,
                    1.0 if csp5_repaired else 0.0,
                ]
                r_val = _eval_calibrator_radius(feat, calibrator)
            elif radius_mode == "constant" or q_src is None or ai not in q_src or not sq_ok:
                r_val = max(q_floor_ppm, g_rad) if (csp5_repaired and atoms_gnn is not None) else const_radius_ppm
            elif radius_mode == "csp5q_half_q90":
                r_val = max(q_floor_ppm, q_scale * q_rad_raw) if math.isfinite(q_rad_raw) else const_radius_ppm
            elif radius_mode == "csp5q_max_q90":
                r_val = max(q_floor_ppm, q_scale * q_max_raw) if math.isfinite(q_max_raw) else const_radius_ppm
            else:
                raise ValueError(f"Unknown radius_mode: {radius_mode}")
            if not math.isfinite(r_val) or r_val < 0.0:
                r_val = const_radius_ppm

        shifts[ai] = float(s_val)
        radii[ai] = float(r_val)
    return shifts, radii, n_repaired


def predict_batch(
    rows: List[Dict[str, Any]],
    *,
    cfg: Dict[str, Any],
    prior_cfg: Dict[str, Any],
    artifacts_c,
    artifacts_q=None,
    artifacts_c_ft=None,
    artifacts_q_ft=None,
    artifacts_gnn=None,
    hose_lookup=None,
    calibrator: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, List[List[float]]], Dict[str, int]]:
    _pin_deterministic_rng(0)
    solvent_res = resolve_solvent("CDCl3", SOLVENT_VOCAB)
    solvent_id = int(solvent_res.solvent_id)

    num_conformers = int(cfg.get("num_conformers", 1))
    max_embed_tries = int(cfg.get("max_embed_tries", 8))
    ff_max_iters = int(cfg.get("ff_max_iters", 200))
    mmff_variant = str(cfg.get("mmff_variant", "MMFF94"))
    prune_rms_thresh = float(cfg.get("prune_rms_thresh", 0.25))
    embed_time_budget_s = float(cfg.get("embed_time_budget_s", 5.0))
    adaptive_conformers = bool(cfg.get("adaptive_conformers", True))
    batch_size = int(cfg.get("batch_size", 64))
    conformer_agg = str(cfg.get("conformer_agg", "median"))
    center_mode = str(cfg.get("center_mode", "csp5"))
    blend_weight = float(cfg.get("blend_weight", 0.5))
    ft_blend_weight = float(cfg.get("ft_blend_weight", 0.0))
    gnn_routing = cfg.get("gnn_routing") or {}
    radius_mode = str(cfg.get("radius_mode", "constant"))
    const_radius_ppm = float(cfg.get("const_radius_ppm", 1.8))
    q_scale = float(cfg.get("q_scale", 1.4))
    q_floor_ppm = float(cfg.get("q_floor_ppm", 0.25))
    dedup_symmetry = bool(cfg.get("dedup_symmetry", True))
    protect_amide = bool(cfg.get("protect_amide_rotation", True))
    protect_cyclic_amide = bool(cfg.get("protect_cyclic_amide", False))
    sym_guard = cfg.get("sym_split_guard_ppm", None)
    if sym_guard is not None:
        sym_guard = float(sym_guard)
    merge_tau = float(cfg.get("merge_threshold_ppm", 0.0))

    stats = {
        "n_inputs": len(rows),
        "n_unique_frags": 0,
        "n_primary_ok": 0,
        "n_retry_3d_ok": 0,
        "n_gnn2d_only": 0,
        "n_prior_fallback": 0,
        "n_atom_guard_repaired": 0,
    }

    # Step 1: Parse inputs & collect unique carbon-containing fragments
    row_frags: Dict[str, List[str]] = {}
    row_temp_k: Dict[str, float] = {}
    row_parse_err: Dict[str, str] = {}
    frag_mol_by_key: Dict[str, Mol] = {}

    for row in rows:
        qid = row["id"]
        smi = row["smiles"]
        row_temp_k[qid] = _resolve_temperature_k(row)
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

    # Canonical reparsed 2D mols so heavy atom indices match Chem.AddHs(Chem.MolFromSmiles(fkey)) 1-to-1
    frag_can_mol: Dict[str, Mol] = {}
    frag_dist_unk: Dict[str, Dict[int, int]] = {}
    frag_dist_chg: Dict[str, Dict[int, int]] = {}
    for fkey in frag_keys:
        cm = Chem.MolFromSmiles(fkey) or frag_mol_by_key[fkey]
        frag_can_mol[fkey] = cm
        du, dc = _compute_atom_topology_distances(cm)
        frag_dist_unk[fkey] = du
        frag_dist_chg[fkey] = dc

    # Optional 2D full-element ChemNMR2DNet predictions on ALL unique fragments (3D-failure immune!)
    frag_gnn_preds: Dict[str, Dict[int, Dict[str, float]]] = {}
    if artifacts_gnn is not None and gnn2d_c13 is not None and frag_keys:
        gnn_list = gnn2d_c13.predict_gnn2d_mols(
            artifacts_gnn, [frag_can_mol[k] for k in frag_keys], batch_size=max(64, batch_size)
        )
        for fkey, gp in zip(frag_keys, gnn_list):
            frag_gnn_preds[fkey] = gp

    # Optional WL-HOSE local environment OOD rarity & IQR lookup on ALL unique fragments
    frag_hose_preds: Dict[str, Dict[int, Dict[str, float]]] = {}
    if hose_lookup is not None and frag_keys:
        for fkey in frag_keys:
            frag_hose_preds[fkey] = hose_lookup.query_mol(frag_can_mol[fkey])

    # Step 2: Embed unique fragments (primary -> logged 3D retry), optionally parallelized via threads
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
            prune_rms_thresh=prune_rms_thresh,
            mmff_variant=mmff_variant,
        )
        if recs:
            return fkey, recs, None, False, None
        retry_log = f"[RETRY-3D] frag={fkey[:60]} primary_err={err}"
        recs2, err2 = _embed_canonical_retry_3d(
            fmol, ff_max_iters=ff_max_iters, mmff_variant=mmff_variant
        )
        if recs2:
            return fkey, recs2, None, True, retry_log
        return fkey, [], f"{err}->{err2}", True, retry_log

    frag_confs: Dict[str, List[dict]] = {}
    frag_used_retry_or_raw: Dict[str, bool] = {}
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
            is_raw = bool(used_retry) or all(r.get("energy_method") == "ETKDG_raw" for r in recs)
            frag_used_retry_or_raw[fkey] = is_raw
            if used_retry:
                stats["n_retry_3d_ok"] += 1
            else:
                stats["n_primary_ok"] += 1
        else:
            frag_used_retry_or_raw[fkey] = True
            frag_embed_err[fkey] = err or "embed_failed"

    # Step 3: Batched neural inference on all embedded conformers, then temp-aware Boltzmann agg
    frag_temp_peaks: Dict[Tuple[str, float], List[List[float]]] = {}
    needed_temps_by_fkey: Dict[str, set[float]] = {}
    for row in rows:
        qid = row["id"]
        if qid in row_parse_err:
            continue
        tk = row_temp_k[qid]
        for fkey in row_frags[qid]:
            needed_temps_by_fkey.setdefault(fkey, set()).add(tk)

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
        df_q = None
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
        df_c_ft = None
        if artifacts_c_ft is not None and ft_blend_weight > 0.0:
            df_c_ft, _, _ = _predict_single_artifact_batch(
                artifacts_c_ft,
                mols_ready,
                smiles_ready,
                mol_ids,
                extra_cols,
                solvent_id=solvent_id,
                batch_size=batch_size,
            )
        df_q_ft = None
        if artifacts_q_ft is not None and ft_blend_weight > 0.0:
            df_q_ft, _, _ = _predict_single_artifact_batch(
                artifacts_q_ft,
                mols_ready,
                smiles_ready,
                mol_ids,
                extra_cols,
                solvent_id=solvent_id,
                batch_size=batch_size,
            )

        # Group mids by temperature_K so each unique temperature gets exact Boltzmann weights
        mids_by_temp: Dict[float, List[int]] = {}
        for mid, fkey in key_by_mid.items():
            for tk in needed_temps_by_fkey.get(fkey, {DEFAULT_BOLTZMANN_TEMPERATURE_K}):
                mids_by_temp.setdefault(tk, []).append(mid)

        for tk, mids_list in sorted(mids_by_temp.items()):
            mid_set = set(mids_list)
            sub_c = df_c if len(mid_set) == len(embedded_keys) else df_c[df_c["molecule_id"].isin(mid_set)]
            agg_c = _aggregate_conformer_df(sub_c, conformer_agg=conformer_agg, temperature_k=tk)
            agg_q: Dict[int, Dict[int, Dict[str, float]]] = {}
            if df_q is not None:
                sub_q = df_q if len(mid_set) == len(embedded_keys) else df_q[df_q["molecule_id"].isin(mid_set)]
                agg_q = _aggregate_conformer_df(sub_q, conformer_agg=conformer_agg, temperature_k=tk)
            agg_c_ft: Dict[int, Dict[int, Dict[str, float]]] = {}
            if df_c_ft is not None:
                sub_cf = df_c_ft if len(mid_set) == len(embedded_keys) else df_c_ft[df_c_ft["molecule_id"].isin(mid_set)]
                agg_c_ft = _aggregate_conformer_df(sub_cf, conformer_agg=conformer_agg, temperature_k=tk)
            agg_q_ft: Dict[int, Dict[int, Dict[str, float]]] = {}
            if df_q_ft is not None:
                sub_qf = df_q_ft if len(mid_set) == len(embedded_keys) else df_q_ft[df_q_ft["molecule_id"].isin(mid_set)]
                agg_q_ft = _aggregate_conformer_df(sub_qf, conformer_agg=conformer_agg, temperature_k=tk)

            for mid in mids_list:
                fkey = key_by_mid[mid]
                atoms_c = agg_c.get(mid)
                atoms_q = agg_q.get(mid) if df_q is not None else None
                atoms_cf = agg_c_ft.get(mid) if df_c_ft is not None else None
                atoms_qf = agg_q_ft.get(mid) if df_q_ft is not None else None
                atoms_g = frag_gnn_preds.get(fkey)
                if not atoms_c and not atoms_g:
                    frag_embed_err[fkey] = "neural_guard_dropped"
                    continue
                if df_q is not None and not atoms_q and atoms_g is None:
                    print(
                        f"[WARN-Q-FALLBACK] frag={fkey[:60]} csp5q dropped; using const_radius_ppm={const_radius_ppm}",
                        file=sys.stderr,
                        flush=True,
                    )

                shifts, radii, n_rep = _merge_and_guard_atom_predictions(
                    rep_mol_by_mid[mid],
                    atoms_c or {},
                    atoms_q,
                    prior_cfg=prior_cfg,
                    center_mode=center_mode,
                    blend_weight=blend_weight,
                    radius_mode=radius_mode,
                    q_scale=q_scale,
                    q_floor_ppm=q_floor_ppm,
                    const_radius_ppm=const_radius_ppm,
                    atoms_c_ft=atoms_cf,
                    atoms_q_ft=atoms_qf,
                    ft_blend_weight=ft_blend_weight,
                    atoms_gnn=atoms_g,
                    atoms_hose=frag_hose_preds.get(fkey),
                    dist_unk=frag_dist_unk.get(fkey),
                    dist_chg=frag_dist_chg.get(fkey),
                    is_retry_or_raw=frag_used_retry_or_raw.get(fkey, False),
                    gnn_routing=gnn_routing,
                    calibrator=calibrator,
                )
                if n_rep > 0:
                    stats["n_atom_guard_repaired"] += n_rep
                    print(
                        f"[WARN-ATOM-GUARD] frag={fkey[:60]} temp={tk} repaired={n_rep}/{len(shifts)} out-of-range atom(s)",
                        file=sys.stderr,
                        flush=True,
                    )

                frag_temp_peaks[(fkey, tk)] = aggregate_carbon_peaks(
                    rep_mol_by_mid[mid],
                    shifts,
                    radii,
                    dedup_symmetry=dedup_symmetry,
                    protect_amide_rotation=protect_amide,
                    protect_cyclic_amide=protect_cyclic_amide,
                    sym_split_guard_ppm=sym_guard,
                    merge_threshold_ppm=merge_tau,
                    max_peaks=MAX_PEAKS,
                )

    # Step 3b: Rescue any 3D-failed fragment directly with 2D ChemNMR2DNet (zero coarse prior fallback!)
    for fkey in frag_keys:
        if fkey in frag_gnn_preds and not any((fkey, tk) in frag_temp_peaks for tk in needed_temps_by_fkey.get(fkey, set())):
            mol_2d = frag_can_mol[fkey]
            shifts, radii, _ = _merge_and_guard_atom_predictions(
                mol_2d,
                {},
                None,
                prior_cfg=prior_cfg,
                center_mode=center_mode,
                blend_weight=blend_weight,
                radius_mode=radius_mode,
                q_scale=q_scale,
                q_floor_ppm=q_floor_ppm,
                const_radius_ppm=const_radius_ppm,
                atoms_gnn=frag_gnn_preds[fkey],
                atoms_hose=frag_hose_preds.get(fkey),
                dist_unk=frag_dist_unk.get(fkey),
                dist_chg=frag_dist_chg.get(fkey),
                is_retry_or_raw=True,
                gnn_routing=gnn_routing,
                calibrator=calibrator,
            )
            pks_2d = aggregate_carbon_peaks(
                mol_2d,
                shifts,
                radii,
                dedup_symmetry=dedup_symmetry,
                protect_amide_rotation=protect_amide,
                protect_cyclic_amide=protect_cyclic_amide,
                sym_split_guard_ppm=sym_guard,
                merge_threshold_ppm=merge_tau,
                max_peaks=MAX_PEAKS,
            )
            for tk in needed_temps_by_fkey.get(fkey, {DEFAULT_BOLTZMANN_TEMPERATURE_K}):
                frag_temp_peaks[(fkey, tk)] = pks_2d
            stats["n_gnn2d_only"] += 1
            print(f"[RESCUE-2D-GNN] frag={fkey[:60]} 3D_err={frag_embed_err.get(fkey)}", file=sys.stderr, flush=True)

    # Step 4: Formal declared prior fallback ONLY for unresolved fragments / parse errors (logged to stderr)
    frag_fallback_peaks: Dict[str, List[List[float]]] = {}
    for fkey in frag_keys:
        if not any((fkey, tk) in frag_temp_peaks for tk in needed_temps_by_fkey.get(fkey, set())):
            reason = frag_embed_err.get(fkey, "unknown_failure")
            print(
                f"[FALLBACK-PRIOR] frag={fkey[:60]} reason={reason}",
                file=sys.stderr,
                flush=True,
            )
            frag_fallback_peaks[fkey] = _prior_fallback_peaks(frag_mol_by_key.get(fkey), prior_cfg)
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

        tk = row_temp_k[qid]
        combined: List[List[float]] = []
        for fkey in row_frags[qid]:
            pks = frag_temp_peaks.get((fkey, tk))
            if pks is None:
                pks = frag_fallback_peaks[fkey]
            combined.extend(pks)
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


def load_solution_assets(sol_dir: Path, cfg: Dict[str, Any], device: str) -> Dict[str, Any]:
    """Strictly load all declared model weights, HOSE lookup, and radius calibrator (hard-fails if missing)."""
    preproc_path = sol_dir / cfg["preprocessor_relpath"]
    csp5_path = sol_dir / cfg["csp5_weights_relpath"]
    artifacts_c = _load_local_csp5_artifacts(csp5_path, preproc_path, device=device)

    artifacts_q = None
    if bool(cfg.get("use_csp5q", False)):
        artifacts_q = _load_local_csp5_artifacts(sol_dir / cfg["csp5q_weights_relpath"], preproc_path, device=device)

    artifacts_c_ft = None
    if cfg.get("csp5_ft_weights_relpath"):
        artifacts_c_ft = _load_local_csp5_artifacts(sol_dir / cfg["csp5_ft_weights_relpath"], preproc_path, device=device)

    artifacts_q_ft = None
    if cfg.get("csp5q_ft_weights_relpath"):
        artifacts_q_ft = _load_local_csp5_artifacts(sol_dir / cfg["csp5q_ft_weights_relpath"], preproc_path, device=device)

    artifacts_gnn = None
    if bool(cfg.get("use_gnn2d", False)):
        if gnn2d_c13 is None:
            raise RuntimeError("config enables use_gnn2d=true but gnn2d_c13 module could not be imported")
        rel_list = cfg.get("gnn2d_weights_relpaths") or []
        if not rel_list:
            raise ValueError("config enables use_gnn2d=true but gnn2d_weights_relpaths is empty")
        artifacts_gnn = gnn2d_c13.load_gnn2d_artifacts([sol_dir / rel for rel in rel_list], device=device)

    hose_lookup = None
    if bool(cfg.get("use_hose", False)):
        if hose_c13 is None:
            raise RuntimeError("config enables use_hose=true but hose_c13 module could not be imported")
        hose_rel = cfg.get("hose_relpath")
        if not hose_rel:
            raise ValueError("config enables use_hose=true but hose_relpath is missing")
        hose_lookup = hose_c13.HOSELookup.load(sol_dir / hose_rel)

    calibrator = None
    if str(cfg.get("radius_mode", "")) == "pinball_calibrator":
        cal_rel = cfg.get("calibrator_relpath")
        if not cal_rel:
            raise ValueError("radius_mode='pinball_calibrator' requires calibrator_relpath")
        cal_path = _require_regular_file(sol_dir / cal_rel, "radius calibrator")
        calibrator = json.loads(cal_path.read_text(encoding="utf-8"))

    return {
        "artifacts_c": artifacts_c,
        "artifacts_q": artifacts_q,
        "artifacts_c_ft": artifacts_c_ft,
        "artifacts_q_ft": artifacts_q_ft,
        "artifacts_gnn": artifacts_gnn,
        "hose_lookup": hose_lookup,
        "calibrator": calibrator,
    }


def main(argv: Sequence[str] | None = None) -> int:
    t_start = time.perf_counter()
    _pin_deterministic_rng(0)
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--task", help="Path to injected instruction.md")
    source.add_argument("--inputs", help="Direct JSONL inputs path for local testing")
    parser.add_argument("--output", default="/root/code/predictions.json")
    parser.add_argument("--solution-dir", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--device", default=None, help="Override config device (auto|cpu|cuda)")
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

    device_req = args.device or os.environ.get("NMR_DEVICE") or str(cfg.get("device", "cpu"))
    device = _resolve_device(device_req)
    gpu_info = f" ({torch.cuda.get_device_name(0)})" if device == "cuda" and torch.cuda.is_available() else ""

    # Hard fail immediately if any declared model weight/asset fails to load
    assets = load_solution_assets(sol_dir, cfg, device=device)

    t_loaded = time.perf_counter() - t_start
    print(
        f"Loaded assets in {t_loaded:.2f}s (device={device}{gpu_info}, "
        f"csp5q={assets['artifacts_q'] is not None}, ft={assets['artifacts_c_ft'] is not None}, "
        f"gnn2d={assets['artifacts_gnn'].num_folds if assets['artifacts_gnn'] is not None else 0}, "
        f"hose={assets['hose_lookup'] is not None}, cal={assets['calibrator'] is not None})",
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
        **assets,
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
