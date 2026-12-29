#!/usr/bin/env python3
"""Chemical symmetry deduplication, median aggregation, and peak post-processing for 13C NMR."""

from __future__ import annotations

import math
from collections import defaultdict
from statistics import median
from typing import Dict, List, Sequence, Tuple

from rdkit import Chem
from rdkit.Chem.rdchem import Mol

# Amide / thioamide / carbamate / urea restricted C-N rotation SMARTS:
# Carbonyl/thiocarbonyl carbon bonded to trivalent sp2-like N carrying two carbon substituents.
_AMIDE_N_SMARTS = Chem.MolFromSmarts("[#6](=[O,S])-[NX3;!R]([#6])([#6])")


def _restricted_amide_n_indices(mol: Mol) -> set[int]:
    if _AMIDE_N_SMARTS is None:
        return set()
    matches = mol.GetSubstructMatches(_AMIDE_N_SMARTS)
    return {m[2] for m in matches}


def carbon_symmetry_groups(
    mol: Mol,
    atom_indices: Sequence[int],
    *,
    protect_amide_rotation: bool = True,
) -> Dict[int, List[int]]:
    """Map each equivalence class key to list of carbon atom indices in `mol`.

    Uses RDKit CanonicalRankAtoms(breakTies=False, includeChirality=True) on `mol`.
    When `protect_amide_rotation=True`, two carbon branches attached to the same
    acyclic amide/carbamate/urea N are NOT merged across the restricted C-N bond.
    """
    ranks = list(Chem.CanonicalRankAtoms(mol, breakTies=False, includeChirality=True))
    groups: Dict[int, List[int]] = defaultdict(list)

    if not protect_amide_rotation:
        for idx in atom_indices:
            groups[int(ranks[int(idx)])].append(int(idx))
        return dict(groups)

    amide_ns = _restricted_amide_n_indices(mol)
    if not amide_ns:
        for idx in atom_indices:
            groups[int(ranks[int(idx)])].append(int(idx))
        return dict(groups)

    # Identify carbon atoms belonging to distinct substituents of a restricted amide N.
    # For each amide N with two same-ranked alpha-carbons (e.g. NMe2, NEt2, N(iPr)2),
    # assign each branch a unique branch tag so cis/trans substituents remain distinct
    # while internal symmetry within each substituent (e.g. CH(CH3)2) is still preserved.
    branch_tag: Dict[int, int] = {}
    tag_counter = 1
    for n_idx in sorted(amide_ns):
        n_atom = mol.GetAtomWithIdx(n_idx)
        c_neighbors = [
            nbr.GetIdx()
            for nbr in n_atom.GetNeighbors()
            if nbr.GetAtomicNum() == 6
            and not any(
                b.GetBondTypeAsDouble() == 2.0
                and b.GetOtherAtom(nbr).GetAtomicNum() in (8, 16)
                for b in nbr.GetBonds()
            )
        ]
        # Only split if two carbon neighbors on the amide N share the same canonical rank
        rank_counts: Dict[int, List[int]] = defaultdict(list)
        for cn in c_neighbors:
            rank_counts[int(ranks[cn])].append(cn)
        for same_rank_cns in rank_counts.values():
            if len(same_rank_cns) < 2:
                continue
            for cn in same_rank_cns:
                # BFS from cn without crossing back through n_idx
                visited = {n_idx, cn}
                stack = [cn]
                cur_tag = tag_counter
                tag_counter += 1
                while stack:
                    cur = stack.pop()
                    branch_tag.setdefault(cur, cur_tag)
                    for nb in mol.GetAtomWithIdx(cur).GetNeighbors():
                        nb_idx = nb.GetIdx()
                        if nb_idx not in visited:
                            visited.add(nb_idx)
                            stack.append(nb_idx)

    # Combine (rank, branch_tag) into a deterministic integer key
    key_map: Dict[Tuple[int, int], int] = {}
    next_key = 0
    for idx in atom_indices:
        i = int(idx)
        composite = (int(ranks[i]), branch_tag.get(i, 0))
        if composite not in key_map:
            key_map[composite] = next_key
            next_key += 1
        groups[key_map[composite]].append(i)
    return dict(groups)


def merge_close_peaks(
    peaks: Sequence[Tuple[float, float]],
    merge_threshold_ppm: float,
) -> List[Tuple[float, float]]:
    """Bounded-diameter clustering of (shift, radius) peaks.

    Guarantees every merged cluster has (max_shift - min_shift) <= merge_threshold_ppm,
    preventing single-linkage chaining avalanches across dense aliphatic regions.
    """
    ordered = sorted(((float(s), max(0.0, float(r))) for s, r in peaks), key=lambda x: x[0])
    if merge_threshold_ppm <= 0.0 or len(ordered) <= 1:
        return ordered

    clusters: List[List[Tuple[float, float]]] = [[ordered[0]]]
    for p in ordered[1:]:
        if (p[0] - clusters[-1][0][0]) <= merge_threshold_ppm:
            clusters[-1].append(p)
        else:
            clusters.append([p])

    merged: List[Tuple[float, float]] = []
    for cl in clusters:
        c_shift = float(median([x[0] for x in cl]))
        half_span = 0.5 * (max(x[0] for x in cl) - min(x[0] for x in cl))
        c_rad = max(x[1] for x in cl) + half_span
        merged.append((c_shift, c_rad))
    return merged


def aggregate_carbon_peaks(
    mol: Mol,
    atom_shifts: Dict[int, float],
    atom_radii: Dict[int, float],
    *,
    dedup_symmetry: bool = True,
    protect_amide_rotation: bool = True,
    sym_split_guard_ppm: float | None = None,
    merge_threshold_ppm: float = 0.0,
    max_peaks: int = 256,
) -> List[List[float]]:
    """Aggregate per-carbon (shift, radius) predictions into an unordered peak list.

    - Uses median (robust center for piecewise-linear L1 loss) within each group.
    - Optional `sym_split_guard_ppm`: if predictions within a symmetry class span
      more than this threshold (e.g. diastereotopic or hindered rotation), keep them
      split rather than collapsing.
    - Optional `merge_threshold_ppm`: bounded-diameter merge of close peaks whose
      cluster span stays <= `merge_threshold_ppm` (median center, expanded max radius).
    - Guarantees 1..max_peaks finite pairs if `atom_shifts` is non-empty.
    """
    if not atom_shifts:
        raise ValueError("atom_shifts must be non-empty")

    sorted_atoms = sorted(atom_shifts.keys())
    peaks: List[Tuple[float, float]] = []

    if not dedup_symmetry:
        for idx in sorted_atoms:
            peaks.append((float(atom_shifts[idx]), max(0.0, float(atom_radii[idx]))))
    else:
        groups = carbon_symmetry_groups(
            mol, sorted_atoms, protect_amide_rotation=protect_amide_rotation
        )
        for members in groups.values():
            vals = [float(atom_shifts[m]) for m in members]
            rads = [max(0.0, float(atom_radii[m])) for m in members]
            if (
                sym_split_guard_ppm is not None
                and len(vals) > 1
                and (max(vals) - min(vals)) > sym_split_guard_ppm
            ):
                for v, r in zip(vals, rads):
                    peaks.append((v, r))
            else:
                peaks.append((float(median(vals)), float(median(rads))))

    peaks = merge_close_peaks(peaks, merge_threshold_ppm)

    # Enforce <= max_peaks by iteratively merging the closest pair if needed
    while len(peaks) > max_peaks:
        best_i = min(range(len(peaks) - 1), key=lambda i: peaks[i + 1][0] - peaks[i][0])
        a, b = peaks[best_i], peaks[best_i + 1]
        center = 0.5 * (a[0] + b[0])
        rad = max(a[1], b[1]) + 0.5 * abs(b[0] - a[0])
        peaks[best_i : best_i + 2] = [(center, rad)]

    out: List[List[float]] = []
    for s, r in peaks:
        if not (math.isfinite(s) and math.isfinite(r)):
            raise ValueError(f"Non-finite peak encountered: ({s}, {r})")
        s_clamped = max(-1_000_000.0, min(1_000_000.0, s))
        r_clamped = max(0.0, min(1_000_000.0, r))
        out.append([round(s_clamped, 4), round(r_clamped, 4)])
    return out
