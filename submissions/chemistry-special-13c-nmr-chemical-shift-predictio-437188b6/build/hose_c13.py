#!/usr/bin/env python3
"""Deterministic cross-platform WL-HOSE (radii 1..4) carbon environment hashing & lookup.

Uses pure integer 64-bit FNV-1a / SplitMix64 mixing on core RDKit chemical attributes
(Z, formal charge, hybridization, total Hs, aromaticity, min ring size, heavy degree, bond type)
so hashes are 100% bit-identical across Windows, Linux, Python versions, and RDKit releases.
"""

from __future__ import annotations

import gzip
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rdkit import Chem

_MASK64 = 0xFFFFFFFFFFFFFFFF
_FNV_OFFSET = 14695981039346656037
_FNV_PRIME = 1099511628211


def _mix64(x: int) -> int:
    x = (x + 0x9E3779B97F4A7C15) & _MASK64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _MASK64
    return (x ^ (x >> 31)) & _MASK64


def compute_wl_hose_hashes(mol: Chem.Mol, max_radius: int = 4) -> Dict[int, Tuple[int, ...]]:
    """Return {carbon_atom_idx: (h_r1, ..., h_rmax)} deterministic 64-bit WL-HOSE hashes."""
    n_atoms = mol.GetNumAtoms()
    ri = mol.GetRingInfo()
    min_ring = [0] * n_atoms
    for ring in ri.AtomRings():
        rlen = len(ring)
        for idx in ring:
            if min_ring[idx] == 0 or rlen < min_ring[idx]:
                min_ring[idx] = rlen

    labels: List[int] = [0] * n_atoms
    c_indices: List[int] = []
    for i, a in enumerate(mol.GetAtoms()):
        z = a.GetAtomicNum()
        if z == 6:
            c_indices.append(i)
        fc = a.GetFormalCharge() + 8
        hyb = int(a.GetHybridization())
        nh = a.GetTotalNumHs()
        ar = 1 if a.GetIsAromatic() else 0
        mr = min(min_ring[i], 8)
        deg = a.GetDegree()
        # Pack small integers cleanly into 64-bit seed and mix
        packed = (
            (z & 0xFF)
            | ((fc & 0x1F) << 8)
            | ((hyb & 0xF) << 13)
            | ((nh & 0xF) << 17)
            | ((ar & 0x1) << 21)
            | ((mr & 0xF) << 22)
            | ((deg & 0xF) << 26)
        )
        labels[i] = _mix64(packed)

    if not c_indices:
        return {}

    nbrs: List[List[Tuple[int, int]]] = [[] for _ in range(n_atoms)]
    for b in mol.GetBonds():
        u = b.GetBeginAtomIdx()
        v = b.GetEndAtomIdx()
        bt = int(b.GetBondTypeAsDouble() * 2)
        ir = 1 if b.IsInRing() else 0
        code = bt * 2 + ir
        nbrs[u].append((v, code))
        nbrs[v].append((u, code))

    per_r: Dict[int, List[int]] = {ci: [] for ci in c_indices}
    cur = labels
    for r in range(1, max_radius + 1):
        nxt = [0] * n_atoms
        r_tag = _mix64(r * 0x517CC1B727220A95)
        for i in range(n_atoms):
            h = (_FNV_OFFSET ^ cur[i] ^ r_tag) & _MASK64
            nb_list = sorted((code, cur[j]) for j, code in nbrs[i])
            for code, nhash in nb_list:
                h = ((h ^ (code + 1)) * _FNV_PRIME) & _MASK64
                h = ((h ^ nhash) * _FNV_PRIME) & _MASK64
            nxt[i] = _mix64(h)
        cur = nxt
        for ci in c_indices:
            per_r[ci].append(cur[ci])

    return {ci: tuple(vals) for ci, vals in per_r.items()}


class HOSELookup:
    """Compact runtime lookup for WL-HOSE shift priors and CDCl3 environment frequencies."""

    def __init__(self, payload: Dict[str, Any]):
        self.version = str(payload.get("version", "unknown"))
        # Convert hex keys to int keys for fast O(1) int dict lookups
        self.shift_tables: Dict[int, Dict[int, Tuple[float, float, int]]] = {}
        for r in (1, 2, 3, 4):
            raw = payload.get("shift_tables", {}).get(f"r{r}", {})
            self.shift_tables[r] = {
                int(k, 16): (float(v[0]), float(v[1]), int(v[2])) for k, v in raw.items()
            }
        self.freq_tables: Dict[int, Dict[int, int]] = {}
        for r in (1, 2, 3):
            raw = payload.get("cdcl3_freq_tables", {}).get(f"r{r}", {})
            self.freq_tables[r] = {int(k, 16): int(v) for k, v in raw.items()}

    @classmethod
    def load(cls, path: Path) -> "HOSELookup":
        p = Path(path)
        if not p.is_file() or p.is_symlink():
            raise FileNotFoundError(f"Missing HOSE table: {p}")
        if p.suffix == ".gz":
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                payload = json.load(fh)
        else:
            payload = json.loads(p.read_text(encoding="utf-8"))
        return cls(payload)

    def query_mol(self, mol: Chem.Mol) -> Dict[int, Dict[str, float]]:
        """Query per-carbon HOSE shift estimate, IQR, matched radius, and CDCl3 OOD rarity."""
        hmap = compute_wl_hose_hashes(mol, max_radius=4)
        out: Dict[int, Dict[str, float]] = {}
        for ci, hvals in hmap.items():
            # Highest radius match with >= 2 samples (or r=1 >= 1)
            best_r = 0
            best_shift = float("nan")
            best_iqr = 5.0
            best_cnt = 0
            for r in (4, 3, 2, 1):
                hit = self.shift_tables[r].get(hvals[r - 1])
                if hit is not None and (hit[2] >= 2 or r == 1):
                    best_r = r
                    best_shift, best_iqr, best_cnt = hit
                    break
            c1 = self.freq_tables[1].get(hvals[0], 0)
            c2 = self.freq_tables[2].get(hvals[1], 0)
            c3 = self.freq_tables[3].get(hvals[2], 0)
            out[ci] = {
                "hose_shift": best_shift,
                "hose_iqr": best_iqr,
                "hose_cnt": float(best_cnt),
                "hose_r": float(best_r),
                "log_cdcl3_c2": math.log1p(c2),
                "log_cdcl3_c3": math.log1p(c3),
                "log_cdcl3_c1": math.log1p(c1),
            }
        return out
