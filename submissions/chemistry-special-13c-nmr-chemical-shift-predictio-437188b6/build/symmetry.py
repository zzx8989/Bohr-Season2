#!/usr/bin/env python3
"""Chemical symmetry deduplication, median aggregation, and peak post-processing for 13C NMR."""

from __future__ import annotations

import math
from collections import defaultdict
from statistics import median
from typing import Dict, List, Sequence, Tuple

from rdkit import Chem
from rdkit.Chem.rdchem import Mol

# Acyclic amide / thioamide / carbamate / urea restricted C-N rotation SMARTS:
# Carbonyl/thiocarbonyl carbon bonded to trivalent sp2-like N carrying two carbon substituents.
_AMIDE_N_SMARTS = Chem.MolFromSmarts("[#6](=[O,S])-[NX3;!R]([#6])([#6])")
# Cyclic amide / thioamide / carbamate / urea restricted C-N rotation SMARTS:
_CYCLIC_AMIDE_N_SMARTS = Chem.MolFromSmarts("[#6](=[O,S])-[NX3;R]([#6])([#6])")
# Cyclic iminium restricted C=N+ rotation SMARTS (e.g. morpholinium / piperidinium):
_CYCLIC_IMINIUM_N_SMARTS = Chem.MolFromSmarts("[#6]=[NX3+;R]([#6])([#6])")


def _restricted_amide_n_indices(mol: Mol) -> set[int]:
    if _AMIDE_N_SMARTS is None:
        return set()
    matches = mol.GetSubstructMatches(_AMIDE_N_SMARTS)
    return {m[2] for m in matches}


def _restricted_cyclic_amide_n_indices(mol: Mol) -> set[int]:
    out: set[int] = set()
    if _CYCLIC_AMIDE_N_SMARTS is not None:
        for m in mol.GetSubstructMatches(_CYCLIC_AMIDE_N_SMARTS):
            out.add(m[2])
    if _CYCLIC_IMINIUM_N_SMARTS is not None:
        for m in mol.GetSubstructMatches(_CYCLIC_IMINIUM_N_SMARTS):
            out.add(m[1])
    return out


def _bfs_distances_avoiding(mol: Mol, start: int, blocked: int) -> Dict[int, int]:
    dist: Dict[int, int] = {start: 0}
    queue = [start]
    head = 0
    while head < len(queue):
        cur = queue[head]
        head += 1
        d = dist[cur]
        for nb in mol.GetAtomWithIdx(cur).GetNeighbors():
            ni = nb.GetIdx()
            if ni == blocked or ni in dist:
                continue
            dist[ni] = d + 1
            queue.append(ni)
    return dist


def carbon_symmetry_groups(
    mol: Mol,
    atom_indices: Sequence[int],
    *,
    protect_amide_rotation: bool = True,
    protect_cyclic_amide: bool = False,
) -> Dict[int, List[int]]:
    """Map each equivalence class key to list of carbon atom indices in `mol`.

    Uses RDKit CanonicalRankAtoms(breakTies=False, includeChirality=True) on `mol`.
    When `protect_amide_rotation=True`, two carbon branches attached to the same
    acyclic amide/carbamate/urea N are NOT merged across the restricted C-N bond.
    When `protect_cyclic_amide=True`, two same-ranked ring carbons adjacent to a
    cyclic amide/thioamide/carbamate/urea or cyclic iminium N are split by shortest
    graph distance avoiding N (leaving equidistant opposite ring atoms unsplit).
    """
    ranks = list(Chem.CanonicalRankAtoms(mol, breakTies=False, includeChirality=True))
    groups: Dict[int, List[int]] = defaultdict(list)

    amide_ns = _restricted_amide_n_indices(mol) if protect_amide_rotation else set()
    cyclic_ns = _restricted_cyclic_amide_n_indices(mol) if protect_cyclic_amide else set()
    if not amide_ns and not cyclic_ns:
        for idx in atom_indices:
            groups[int(ranks[int(idx)])].append(int(idx))
        return dict(groups)

    # Identify carbon atoms belonging to distinct substituents of a restricted amide N.
    branch_tag: Dict[int, Tuple[int, ...]] = {}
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
        rank_counts: Dict[int, List[int]] = defaultdict(list)
        for cn in c_neighbors:
            rank_counts[int(ranks[cn])].append(cn)
        for same_rank_cns in rank_counts.values():
            if len(same_rank_cns) < 2:
                continue
            for cn in same_rank_cns:
                visited = {n_idx, cn}
                stack = [cn]
                cur_tag = tag_counter
                tag_counter += 1
                while stack:
                    cur = stack.pop()
                    prev = branch_tag.get(cur, ())
                    branch_tag[cur] = prev + (cur_tag,)
                    for nb in mol.GetAtomWithIdx(cur).GetNeighbors():
                        nb_idx = nb.GetIdx()
                        if nb_idx not in visited:
                            visited.add(nb_idx)
                            stack.append(nb_idx)

    # Cyclic amide / cyclic iminium: split each ring atom strictly toward its closer alpha-carbon
    # (shortest path avoiding the amide/iminium N). Equidistant atoms stay unsplit.
    for n_idx in sorted(cyclic_ns):
        n_atom = mol.GetAtomWithIdx(n_idx)
        c_neighbors = [
            nbr.GetIdx()
            for nbr in n_atom.GetNeighbors()
            if nbr.GetAtomicNum() == 6
            and nbr.IsInRing()
            and not any(
                b.GetBondTypeAsDouble() == 2.0
                and b.GetOtherAtom(nbr).GetAtomicNum() in (8, 16)
                for b in nbr.GetBonds()
            )
            and not (mol.GetBondBetweenAtoms(n_idx, nbr.GetIdx()).GetBondTypeAsDouble() == 2.0)
        ]
        rank_counts: Dict[int, List[int]] = defaultdict(list)
        for cn in c_neighbors:
            rank_counts[int(ranks[cn])].append(cn)
        for same_rank_cns in rank_counts.values():
            if len(same_rank_cns) < 2:
                continue
            # Use shortest-path distance from each same-ranked alpha-carbon avoiding n_idx
            dist_maps = [(cn, _bfs_distances_avoiding(mol, cn, n_idx)) for cn in sorted(same_rank_cns)]
            cn_tags = {cn: tag_counter + k for k, (cn, _) in enumerate(dist_maps)}
            tag_counter += len(dist_maps)
            for idx in atom_indices:
                i = int(idx)
                if i == n_idx:
                    continue
                dists = [(dmap.get(i, 10**9), cn) for cn, dmap in dist_maps]
                min_d = min(d for d, _ in dists)
                if min_d >= 10**9:
                    continue
                winners = [cn for d, cn in dists if d == min_d]
                if len(winners) == 1:
                    prev = branch_tag.get(i, ())
                    branch_tag[i] = prev + (cn_tags[winners[0]],)

    # Combine (rank, branch_tag) into a deterministic integer key
    key_map: Dict[Tuple[int, Tuple[int, ...]], int] = {}
    next_key = 0
    for idx in atom_indices:
        i = int(idx)
        composite = (int(ranks[i]), branch_tag.get(i, ()))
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
    protect_cyclic_amide: bool = False,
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
            mol,
            sorted_atoms,
            protect_amide_rotation=protect_amide_rotation,
            protect_cyclic_amide=protect_cyclic_amide,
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
