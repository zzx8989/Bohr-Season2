#!/usr/bin/env python3
"""Full-element 2D chemical-bond / formal-charge / stereo / HALA Graph Neural Network for 13C NMR (CDCl3).

Pure PyTorch + RDKit (zero PyG/DGL/torch-scatter dependencies) so it trains fast on RTX 4090
and runs deterministically on both CUDA and CPU inside the offline competition container.

Architecture (`ChemNMR2DNet`):
  - Full periodic-table atom encoder (Z=0..118, formal charge, hybridization, H count, degree,
    valence, aromaticity, ring sizes 3..8+, ring count, tetrahedral chiral tag & CIP R/S,
    radical electrons, Pauling EN, covalent radius, periodic group/period, Gasteiger partial
    charge, explicit alpha/beta HALA heavy-atom & electronegative neighbor counts).
  - Rich directed bond encoder (bond type, conjugation, ring & min ring size, E/Z stereo,
    amide/rotatable indicators).
  - Hybrid Residual Edge-Gated GINE layers interleaved with Shortest-Path-Distance (SPD)
    biased Graphormer self-attention layers (capturing 1-hop to 10-hop inductive, steric,
    conjugative, para-ring, transannular, and salt effects).
  - Dual output heads per carbon atom:
      1) shift_ppm (center chemical shift)
      2) radius_ppm (softplus uncertainty half-width calibrated to tau=0.90 pinball loss)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from rdkit import Chem
from rdkit.Chem import AllChem

# ---------------------------------------------------------------------------
# Periodic table reference tables (Z = 0..118) for periodic-trend generalization
# ---------------------------------------------------------------------------
# Pauling electronegativity (0.0 if unknown / noble gas)
_PAULING_EN: Dict[int, float] = {
    1: 2.20, 3: 0.98, 4: 1.57, 5: 2.04, 6: 2.55, 7: 3.04, 8: 3.44, 9: 3.98,
    11: 0.93, 12: 1.31, 13: 1.61, 14: 1.90, 15: 2.19, 16: 2.58, 17: 3.16,
    19: 0.82, 20: 1.00, 21: 1.36, 22: 1.54, 23: 1.63, 24: 1.66, 25: 1.55,
    26: 1.83, 27: 1.88, 28: 1.91, 29: 1.90, 30: 1.65, 31: 1.81, 32: 2.01,
    33: 2.18, 34: 2.55, 35: 2.96, 37: 0.82, 38: 0.95, 39: 1.22, 40: 1.33,
    41: 1.60, 42: 2.16, 44: 2.20, 45: 2.28, 46: 2.20, 47: 1.93, 48: 1.69,
    49: 1.78, 50: 1.96, 51: 2.05, 52: 2.10, 53: 2.66, 55: 0.79, 56: 0.89,
    72: 1.30, 73: 1.50, 74: 2.36, 75: 1.90, 76: 2.20, 77: 2.20, 78: 2.28,
    79: 2.54, 80: 2.00, 81: 1.62, 82: 2.33, 83: 2.02,
}

# Approximate covalent radius in Angstroms
_COV_RAD: Dict[int, float] = {
    1: 0.31, 3: 1.28, 4: 0.96, 5: 0.84, 6: 0.76, 7: 0.71, 8: 0.66, 9: 0.57,
    11: 1.66, 12: 1.41, 13: 1.21, 14: 1.11, 15: 1.07, 16: 1.05, 17: 1.02,
    19: 2.03, 20: 1.76, 22: 1.60, 24: 1.39, 25: 1.39, 26: 1.32, 27: 1.26,
    28: 1.24, 29: 1.32, 30: 1.22, 31: 1.22, 32: 1.20, 33: 1.19, 34: 1.20,
    35: 1.20, 40: 1.75, 42: 1.54, 44: 1.46, 45: 1.42, 46: 1.39, 47: 1.45,
    50: 1.39, 51: 1.39, 52: 1.38, 53: 1.39, 74: 1.62, 75: 1.51, 76: 1.44,
    77: 1.41, 78: 1.36, 79: 1.36, 80: 1.32, 82: 1.46, 83: 1.48,
}

_METAL_Z = frozenset(
    list(range(3, 5))
    + list(range(11, 14))
    + list(range(19, 32))
    + list(range(37, 51))
    + list(range(55, 84))
    + list(range(87, 119))
)


def _period_group(z: int) -> Tuple[int, int]:
    """Return (period 1..7, group 1..18) for atomic number z."""
    if z <= 0:
        return 0, 0
    if z <= 2:
        return 1, 1 if z == 1 else 18
    if z <= 10:
        g = z - 2
        return 2, g if g <= 2 else g + 10
    if z <= 18:
        g = z - 10
        return 3, g if g <= 2 else g + 10
    if z <= 36:
        return 4, z - 18
    if z <= 54:
        return 5, z - 36
    if z <= 86:
        if z <= 56:
            return 6, z - 54
        if z <= 71:
            return 6, 3  # Lanthanides
        return 6, z - 68
    return 7, 3


_HYB_MAP = {
    Chem.rdchem.HybridizationType.UNSPECIFIED: 0,
    Chem.rdchem.HybridizationType.S: 1,
    Chem.rdchem.HybridizationType.SP: 2,
    Chem.rdchem.HybridizationType.SP2: 3,
    Chem.rdchem.HybridizationType.SP3: 4,
    Chem.rdchem.HybridizationType.SP3D: 5,
    Chem.rdchem.HybridizationType.SP3D2: 6,
}

_CHIRAL_MAP = {
    Chem.rdchem.ChiralType.CHI_UNSPECIFIED: 0,
    Chem.rdchem.ChiralType.CHI_TETRAHEDRAL_CW: 1,
    Chem.rdchem.ChiralType.CHI_TETRAHEDRAL_CCW: 2,
}

_BOND_TYPE_MAP = {
    Chem.rdchem.BondType.SINGLE: 0,
    Chem.rdchem.BondType.DOUBLE: 1,
    Chem.rdchem.BondType.TRIPLE: 2,
    Chem.rdchem.BondType.AROMATIC: 3,
}

_BOND_STEREO_MAP = {
    Chem.rdchem.BondStereo.STEREONONE: 0,
    Chem.rdchem.BondStereo.STEREOANY: 1,
    Chem.rdchem.BondStereo.STEREOZ: 2,
    Chem.rdchem.BondStereo.STEREOE: 3,
    Chem.rdchem.BondStereo.STEREOCIS: 4,
    Chem.rdchem.BondStereo.STEREOTRANS: 5,
}

# Categorical cardinalities (atom_cat has 10 columns, edge_cat has 5 columns)
ATOM_CAT_DIMS: Tuple[int, ...] = (
    119,  # 0: atomic num 0..118
    9,    # 1: formal charge -4..+4 -> 0..8
    8,    # 2: hybridization 0..7
    6,    # 3: total H count 0..5+
    8,    # 4: heavy degree 0..7+
    10,   # 5: total valence 0..9+
    2,    # 6: is_aromatic
    4,    # 7: chiral tag 0..3
    3,    # 8: CIP code (0=none, 1=R, 2=S)
    4,    # 9: num rings containing atom 0..3+
)

ATOM_CONT_DIM = 30

EDGE_CAT_DIMS: Tuple[int, ...] = (
    5,  # 0: bond type (single, double, triple, aromatic, other/dative)
    2,  # 1: is conjugated
    2,  # 2: is in ring
    7,  # 3: min ring size (0=none, 1=3, 2=4, 3=5, 4=6, 5=7, 6>=8)
    6,  # 4: bond stereo
)

EDGE_CONT_DIM = 4  # bond_order, is_rotatable_like, is_amide_cn, same_elem
MAX_SPD = 11       # 0..10 + 11 (disconnected / >=11)


def featurize_mol_2d(mol: Chem.Mol) -> Dict[str, np.ndarray]:
    """Convert an RDKit Mol (no explicit H's) into compact numpy arrays for ChemNMR2DNet.

    Returns dict with:
      - atom_cat:  int16 [N, 10]
      - atom_cont: float32 [N, 30]
      - edge_index: int32 [2, E]
      - edge_cat:  int16 [E, 5]
      - edge_cont: float32 [E, 4]
      - spd:       int8 [N, N]  (shortest-path distance clipped to 0..11)
      - carbon_idx: int32 [N_c]
    """
    n = mol.GetNumAtoms()
    # Best-effort stereochemistry + Gasteiger charges (never fails on exotic metals/hypervalent S)
    work = Chem.Mol(mol)
    try:
        Chem.AssignStereochemistry(work, cleanIt=False, force=False)
    except Exception:
        pass
    try:
        AllChem.ComputeGasteigerCharges(work)
    except Exception:
        pass

    ri = work.GetRingInfo()
    atom_rings = ri.AtomRings()
    ring_count = [0] * n
    ring_sizes = [set() for _ in range(n)]
    for ring in atom_rings:
        rlen = len(ring)
        for idx in ring:
            ring_count[idx] += 1
            ring_sizes[idx].add(rlen)

    # Precompute adjacency list for alpha/beta HALA & inductive descriptors
    adj: List[List[int]] = [[] for _ in range(n)]
    z_list = [min(118, max(0, int(a.GetAtomicNum()))) for a in work.GetAtoms()]
    for b in work.GetBonds():
        u = b.GetBeginAtomIdx()
        v = b.GetEndAtomIdx()
        adj[u].append(v)
        adj[v].append(u)

    atom_cat = np.zeros((n, len(ATOM_CAT_DIMS)), dtype=np.int16)
    atom_cont = np.zeros((n, ATOM_CONT_DIM), dtype=np.float32)
    carbon_idx: List[int] = []

    for i, a in enumerate(work.GetAtoms()):
        z = z_list[i]
        if z == 6:
            carbon_idx.append(i)
        fc = max(-4, min(4, int(a.GetFormalCharge()))) + 4
        hyb = _HYB_MAP.get(a.GetHybridization(), 7)
        nh = min(5, max(0, int(a.GetTotalNumHs())))
        deg = min(7, max(0, int(a.GetDegree())))
        val = min(9, max(0, int(a.GetTotalValence())))
        arom = 1 if a.GetIsAromatic() else 0
        chiral = _CHIRAL_MAP.get(a.GetChiralTag(), 3)
        cip = 0
        if a.HasProp("_CIPCode"):
            c_str = a.GetProp("_CIPCode")
            if c_str == "R":
                cip = 1
            elif c_str == "S":
                cip = 2
        rc = min(3, ring_count[i])

        atom_cat[i] = (z, fc, hyb, nh, deg, val, arom, chiral, cip, rc)

        # Continuous features
        en = _PAULING_EN.get(z, 2.0)
        cr = _COV_RAD.get(z, 1.30)
        per, grp = _period_group(z)
        g_chg = 0.0
        if a.HasProp("_GasteigerCharge"):
            try:
                gv = float(a.GetProp("_GasteigerCharge"))
                if math.isfinite(gv):
                    g_chg = max(-2.0, min(2.0, gv))
            except Exception:
                g_chg = 0.0

        rset = ring_sizes[i]
        r3 = 1.0 if 3 in rset else 0.0
        r4 = 1.0 if 4 in rset else 0.0
        r5 = 1.0 if 5 in rset else 0.0
        r6 = 1.0 if 6 in rset else 0.0
        r7 = 1.0 if 7 in rset else 0.0
        r8p = 1.0 if any(s >= 8 for s in rset) else 0.0

        # Alpha (1-hop) and Beta (2-hop) neighbor composition (critical for HALA & inductive shifts!)
        a_zmax = 0
        a_i = a_br = a_cl = a_f = a_o = a_n = a_s = a_p = a_si = a_b = a_se = a_met = 0
        a_en_sum = 0.0
        beta_set = set()
        for nb in adj[i]:
            nz = z_list[nb]
            if nz > a_zmax:
                a_zmax = nz
            a_en_sum += _PAULING_EN.get(nz, 2.0)
            if nz == 53:
                a_i += 1
            elif nz == 35:
                a_br += 1
            elif nz == 17:
                a_cl += 1
            elif nz == 9:
                a_f += 1
            elif nz == 8:
                a_o += 1
            elif nz == 7:
                a_n += 1
            elif nz == 16:
                a_s += 1
            elif nz == 15:
                a_p += 1
            elif nz == 14:
                a_si += 1
            elif nz == 5:
                a_b += 1
            elif nz == 34:
                a_se += 1
            if nz in _METAL_Z:
                a_met += 1
            for bnb in adj[nb]:
                if bnb != i:
                    beta_set.add(bnb)

        b_i = b_br = b_f = b_on = 0
        b_zmax = 0
        for bnb in beta_set:
            bz = z_list[bnb]
            if bz > b_zmax:
                b_zmax = bz
            if bz == 53:
                b_i += 1
            elif bz == 35:
                b_br += 1
            elif bz == 9:
                b_f += 1
            elif bz in (7, 8):
                b_on += 1

        atom_cont[i] = (
            (en - 2.5) / 1.0,
            (cr - 0.8) / 0.5,
            per / 7.0,
            grp / 18.0,
            g_chg,
            float(min(2, a.GetNumRadicalElectrons())),
            r3, r4, r5, r6, r7, r8p,
            a_zmax / 80.0,
            a_en_sum / 10.0,
            float(a_i), float(a_br), float(a_cl), float(a_f),
            float(a_o), float(a_n), float(a_s), float(a_p),
            float(a_si), float(a_b), float(a_se), float(a_met),
            b_zmax / 80.0,
            float(b_i + b_br),
            float(b_f),
            float(b_on) / 4.0,
        )

    # Precompute bond minimum ring size
    bond_rings = ri.BondRings()
    n_bonds = work.GetNumBonds()
    bond_min_ring = [0] * n_bonds
    for ring in bond_rings:
        rlen = len(ring)
        for bi in ring:
            if bond_min_ring[bi] == 0 or rlen < bond_min_ring[bi]:
                bond_min_ring[bi] = rlen

    src_list: List[int] = []
    dst_list: List[int] = []
    e_cat_list: List[Tuple[int, int, int, int, int]] = []
    e_cont_list: List[Tuple[float, float, float, float]] = []

    for bi, b in enumerate(work.GetBonds()):
        u = b.GetBeginAtomIdx()
        v = b.GetEndAtomIdx()
        bt = _BOND_TYPE_MAP.get(b.GetBondType(), 4)
        conj = 1 if b.GetIsConjugated() else 0
        in_r = 1 if b.IsInRing() else 0
        mr = bond_min_ring[bi]
        if mr == 0:
            mr_cat = 0
        elif mr <= 7:
            mr_cat = max(1, mr - 2)  # 3->1, 4->2, 5->3, 6->4, 7->5
        else:
            mr_cat = 6
        st = _BOND_STEREO_MAP.get(b.GetStereo(), 0)
        bo = float(b.GetBondTypeAsDouble())
        au = work.GetAtomWithIdx(u)
        av = work.GetAtomWithIdx(v)
        is_rot = 1.0 if (bt == 0 and not in_r and au.GetDegree() > 1 and av.GetDegree() > 1) else 0.0
        # Amide C-N indicator
        is_amide_cn = 0.0
        if bt == 0 and {z_list[u], z_list[v]} == {6, 7}:
            c_idx = u if z_list[u] == 6 else v
            c_atom = work.GetAtomWithIdx(c_idx)
            if any(
                nb_b.GetBondTypeAsDouble() == 2.0 and nb_b.GetOtherAtom(c_atom).GetAtomicNum() in (8, 16)
                for nb_b in c_atom.GetBonds()
            ):
                is_amide_cn = 1.0
        same_z = 1.0 if z_list[u] == z_list[v] else 0.0

        cat_tup = (bt, conj, in_r, mr_cat, st)
        cont_tup = (bo / 3.0, is_rot, is_amide_cn, same_z)

        # Bidirectional edges
        src_list.append(u)
        dst_list.append(v)
        e_cat_list.append(cat_tup)
        e_cont_list.append(cont_tup)

        src_list.append(v)
        dst_list.append(u)
        e_cat_list.append(cat_tup)
        e_cont_list.append(cont_tup)

    if src_list:
        edge_index = np.asarray([src_list, dst_list], dtype=np.int32)
        edge_cat = np.asarray(e_cat_list, dtype=np.int16)
        edge_cont = np.asarray(e_cont_list, dtype=np.float32)
    else:
        edge_index = np.zeros((2, 0), dtype=np.int32)
        edge_cat = np.zeros((0, len(EDGE_CAT_DIMS)), dtype=np.int16)
        edge_cont = np.zeros((0, EDGE_CONT_DIM), dtype=np.float32)

    # Shortest-path distance matrix clipped to 0..11 (11 = disconnected or >=11)
    dmat = Chem.GetDistanceMatrix(work)
    spd = np.where((dmat >= 0.0) & (dmat < MAX_SPD), np.rint(dmat), float(MAX_SPD)).astype(np.int8)

    return {
        "atom_cat": atom_cat,
        "atom_cont": atom_cont,
        "edge_index": edge_index,
        "edge_cat": edge_cat,
        "edge_cont": edge_cont,
        "spd": spd,
        "carbon_idx": np.asarray(carbon_idx, dtype=np.int32),
    }


def collate_graphs_2d(graphs: Sequence[Dict[str, np.ndarray]]) -> Dict[str, torch.Tensor]:
    """Pack a batch of featurized 2D graphs into flat GINE tensors + padded Graphormer SPD tensors."""
    bsz = len(graphs)
    n_atoms_list = [int(g["atom_cat"].shape[0]) for g in graphs]
    max_n = max(n_atoms_list) if n_atoms_list else 1
    total_atoms = sum(n_atoms_list)

    atom_cat = np.concatenate([g["atom_cat"] for g in graphs], axis=0)
    atom_cont = np.concatenate([g["atom_cont"] for g in graphs], axis=0)

    # Offset edge_index & track per-graph atom slices
    edge_indices = []
    edge_cats = []
    edge_conts = []
    spd_pad = np.full((bsz, max_n, max_n), MAX_SPD, dtype=np.int64)
    pad_mask = np.zeros((bsz, max_n), dtype=np.bool_)
    flat_to_pad_b = np.empty(total_atoms, dtype=np.int64)
    flat_to_pad_i = np.empty(total_atoms, dtype=np.int64)

    offset = 0
    for bi, g in enumerate(graphs):
        na = n_atoms_list[bi]
        pad_mask[bi, :na] = True
        spd_pad[bi, :na, :na] = g["spd"]
        flat_to_pad_b[offset : offset + na] = bi
        flat_to_pad_i[offset : offset + na] = np.arange(na, dtype=np.int64)
        ei = g["edge_index"]
        if ei.shape[1] > 0:
            edge_indices.append(ei + offset)
            edge_cats.append(g["edge_cat"])
            edge_conts.append(g["edge_cont"])
        offset += na

    if edge_indices:
        edge_index_t = torch.from_numpy(np.concatenate(edge_indices, axis=1).astype(np.int64))
        edge_cat_t = torch.from_numpy(np.concatenate(edge_cats, axis=0).astype(np.int64))
        edge_cont_t = torch.from_numpy(np.concatenate(edge_conts, axis=0))
    else:
        edge_index_t = torch.zeros((2, 0), dtype=torch.long)
        edge_cat_t = torch.zeros((0, len(EDGE_CAT_DIMS)), dtype=torch.long)
        edge_cont_t = torch.zeros((0, EDGE_CONT_DIM), dtype=torch.float32)

    return {
        "atom_cat": torch.from_numpy(atom_cat.astype(np.int64)),
        "atom_cont": torch.from_numpy(atom_cont),
        "edge_index": edge_index_t,
        "edge_cat": edge_cat_t,
        "edge_cont": edge_cont_t,
        "spd": torch.from_numpy(spd_pad),
        "pad_mask": torch.from_numpy(pad_mask),
        "flat_to_pad_b": torch.from_numpy(flat_to_pad_b),
        "flat_to_pad_i": torch.from_numpy(flat_to_pad_i),
        "n_atoms": torch.tensor(n_atoms_list, dtype=torch.long),
    }


# ---------------------------------------------------------------------------
# Neural Architecture: Residual Edge-Gated GINE + SPD Graphormer
# ---------------------------------------------------------------------------
class EdgeGatedGINELayer(nn.Module):
    """Residual GINE message passing layer with explicit edge state update & gating."""

    def __init__(self, d_model: int, dropout: float = 0.1):
        super().__init__()
        self.norm_h = nn.LayerNorm(d_model)
        self.norm_e = nn.LayerNorm(d_model)
        self.msg_lin = nn.Linear(d_model * 2, d_model)
        self.gate_lin = nn.Linear(d_model * 3, d_model)
        self.node_ffn = nn.Sequential(
            nn.Linear(d_model * 2, d_model * 2),
            nn.SiLU(),
            nn.Dropout(dropout),
            nn.Linear(d_model * 2, d_model),
            nn.Dropout(dropout),
        )
        self.edge_ffn = nn.Sequential(
            nn.Linear(d_model * 3, d_model),
            nn.SiLU(),
            nn.Dropout(dropout),
            nn.Linear(d_model, d_model),
            nn.Dropout(dropout),
        )

    def forward(
        self,
        h: torch.Tensor,
        e: torch.Tensor,
        edge_index: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        if edge_index.numel() == 0:
            return h, e
        h_n = self.norm_h(h)
        e_n = self.norm_e(e)
        src = edge_index[0]
        dst = edge_index[1]
        h_src = h_n[src]
        h_dst = h_n[dst]

        # Gated message from src -> dst conditioned on edge representation
        m = F.silu(self.msg_lin(torch.cat([h_src, e_n], dim=-1)))
        g = torch.sigmoid(self.gate_lin(torch.cat([h_src, h_dst, e_n], dim=-1)))
        gated_m = m * g

        agg = torch.zeros_like(h_n)
        agg.index_add_(0, dst, gated_m.to(agg.dtype))

        h = h + self.node_ffn(torch.cat([h_n, agg], dim=-1))
        e = e + self.edge_ffn(torch.cat([h_src, h_dst, e_n], dim=-1))
        return h, e


class SPDGraphAttentionLayer(nn.Module):
    """Multi-head self-attention with learned Shortest-Path-Distance (SPD) relative bias."""

    def __init__(self, d_model: int, n_heads: int = 8, dropout: float = 0.1):
        super().__init__()
        assert d_model % n_heads == 0
        self.d_model = d_model
        self.n_heads = n_heads
        self.d_head = d_model // n_heads

        self.norm1 = nn.LayerNorm(d_model)
        self.qkv = nn.Linear(d_model, d_model * 3)
        self.proj = nn.Linear(d_model, d_model)
        self.spd_bias = nn.Embedding(MAX_SPD + 1, n_heads)
        self.attn_drop = nn.Dropout(dropout)
        self.proj_drop = nn.Dropout(dropout)

        self.norm2 = nn.LayerNorm(d_model)
        self.ffn = nn.Sequential(
            nn.Linear(d_model, d_model * 2),
            nn.SiLU(),
            nn.Dropout(dropout),
            nn.Linear(d_model * 2, d_model),
            nn.Dropout(dropout),
        )

    def forward(
        self,
        h: torch.Tensor,
        spd: torch.Tensor,
        pad_mask: torch.Tensor,
        flat_to_pad_b: torch.Tensor,
        flat_to_pad_i: torch.Tensor,
    ) -> torch.Tensor:
        bsz, max_n = pad_mask.shape
        x_pad = torch.zeros((bsz, max_n, self.d_model), device=h.device, dtype=h.dtype)
        x_pad[flat_to_pad_b, flat_to_pad_i] = self.norm1(h)

        qkv = self.qkv(x_pad).view(bsz, max_n, 3, self.n_heads, self.d_head)
        q = qkv[:, :, 0].transpose(1, 2)  # [B, H, N, Dh]
        k = qkv[:, :, 1].transpose(1, 2)
        v = qkv[:, :, 2].transpose(1, 2)

        scores = torch.matmul(q, k.transpose(-2, -1)) * (self.d_head ** -0.5)
        # Add SPD bias: [B, N, N, H] -> [B, H, N, N]
        bias = self.spd_bias(spd).permute(0, 3, 1, 2)
        scores = scores + bias.to(scores.dtype)
        key_mask = (~pad_mask).unsqueeze(1).unsqueeze(2)  # [B, 1, 1, N]
        scores = scores.masked_fill(key_mask, -1e4)

        attn = F.softmax(scores, dim=-1)
        attn = self.attn_drop(attn)
        out = torch.matmul(attn, v).transpose(1, 2).contiguous().view(bsz, max_n, self.d_model)
        out_flat = self.proj_drop(self.proj(out[flat_to_pad_b, flat_to_pad_i]))

        h = h + out_flat
        h = h + self.ffn(self.norm2(h))
        return h


class ChemNMR2DNet(nn.Module):
    """Hybrid 2D Edge-Gated GINE + SPD-Biased Graphormer for 13C NMR shift & radius prediction."""

    def __init__(
        self,
        d_model: int = 256,
        n_gine_layers: int = 6,
        n_heads: int = 8,
        attn_after_layers: Sequence[int] = (2, 5),
        dropout: float = 0.08,
        shift_mean: float = 95.0,
        shift_scale: float = 55.0,
    ):
        super().__init__()
        self.config = {
            "d_model": int(d_model),
            "n_gine_layers": int(n_gine_layers),
            "n_heads": int(n_heads),
            "attn_after_layers": [int(x) for x in attn_after_layers],
            "dropout": float(dropout),
            "shift_mean": float(shift_mean),
            "shift_scale": float(shift_scale),
        }
        self.shift_mean = float(shift_mean)
        self.shift_scale = float(shift_scale)

        # Atom categorical embeddings + continuous projection
        self.atom_embs = nn.ModuleList([nn.Embedding(dim, d_model) for dim in ATOM_CAT_DIMS])
        self.atom_cont_proj = nn.Sequential(
            nn.Linear(ATOM_CONT_DIM, d_model),
            nn.SiLU(),
            nn.Linear(d_model, d_model),
        )
        self.atom_in_norm = nn.LayerNorm(d_model)

        # Edge categorical embeddings + continuous projection
        self.edge_embs = nn.ModuleList([nn.Embedding(dim, d_model) for dim in EDGE_CAT_DIMS])
        self.edge_cont_proj = nn.Linear(EDGE_CONT_DIM, d_model)
        self.edge_in_norm = nn.LayerNorm(d_model)

        self.gine_layers = nn.ModuleList([EdgeGatedGINELayer(d_model, dropout=dropout) for _ in range(n_gine_layers)])
        self.attn_positions = set(int(x) for x in attn_after_layers)
        self.attn_layers = nn.ModuleDict(
            {str(pos): SPDGraphAttentionLayer(d_model, n_heads=n_heads, dropout=dropout) for pos in sorted(self.attn_positions)}
        )

        self.out_norm = nn.LayerNorm(d_model)
        self.shift_head = nn.Sequential(
            nn.Linear(d_model, d_model),
            nn.SiLU(),
            nn.Linear(d_model, 1),
        )
        self.radius_head = nn.Sequential(
            nn.Linear(d_model, d_model // 2),
            nn.SiLU(),
            nn.Linear(d_model // 2, 1),
        )
        # Initialize radius bias around ~1.2 ppm
        nn.init.constant_(self.radius_head[-1].bias, 0.8)

    def forward(self, batch: Dict[str, torch.Tensor]) -> Tuple[torch.Tensor, torch.Tensor]:
        ac = batch["atom_cat"]
        h = self.atom_cont_proj(batch["atom_cont"])
        for j, emb in enumerate(self.atom_embs):
            h = h + emb(ac[:, j])
        h = self.atom_in_norm(h)

        ec = batch["edge_cat"]
        if ec.shape[0] > 0:
            e = self.edge_cont_proj(batch["edge_cont"])
            for j, emb in enumerate(self.edge_embs):
                e = e + emb(ec[:, j])
            e = self.edge_in_norm(e)
        else:
            e = torch.zeros((0, h.shape[-1]), device=h.device, dtype=h.dtype)

        edge_index = batch["edge_index"]
        spd = batch["spd"]
        pad_mask = batch["pad_mask"]
        f2b = batch["flat_to_pad_b"]
        f2i = batch["flat_to_pad_i"]

        for li, layer in enumerate(self.gine_layers):
            h, e = layer(h, e, edge_index)
            if li in self.attn_positions:
                h = self.attn_layers[str(li)](h, spd, pad_mask, f2b, f2i)

        h = self.out_norm(h)
        shift = self.shift_head(h).squeeze(-1) * self.shift_scale + self.shift_mean
        radius = F.softplus(self.radius_head(h).squeeze(-1)) + 0.08
        return shift, radius


# ---------------------------------------------------------------------------
# Inference artifact loader & batched predictor (supports multi-fold ensemble)
# ---------------------------------------------------------------------------
@dataclass
class GNN2DArtifacts:
    models: List[ChemNMR2DNet]
    device: str

    @property
    def num_folds(self) -> int:
        return len(self.models)


def load_gnn2d_artifacts(weight_paths: Sequence[Path], device: str = "cpu") -> GNN2DArtifacts:
    """Strictly load 1..K ChemNMR2DNet fold checkpoints (supports fp16 or fp32 state dicts)."""
    models: List[ChemNMR2DNet] = []
    for wp in weight_paths:
        p = Path(wp)
        if not p.is_file() or p.is_symlink():
            raise FileNotFoundError(f"Missing ChemNMR2DNet checkpoint: {p}")
        ckpt = torch.load(p, map_location="cpu", weights_only=True)
        if not isinstance(ckpt, dict) or "state_dict" not in ckpt or "config" not in ckpt:
            raise ValueError(f"Invalid ChemNMR2DNet checkpoint format: {p}")
        model = ChemNMR2DNet(**ckpt["config"])
        sd = {k: v.float() for k, v in ckpt["state_dict"].items()}
        missing, unexpected = model.load_state_dict(sd, strict=True)
        if missing or unexpected:
            raise RuntimeError(f"Strict load mismatch for {p}: missing={missing}, unexpected={unexpected}")
        model.eval()
        model.to(device)
        models.append(model)
    if not models:
        raise ValueError("No ChemNMR2DNet checkpoints supplied")
    return GNN2DArtifacts(models=models, device=device)


@torch.no_grad()
def predict_gnn2d_mols(
    artifacts: GNN2DArtifacts,
    mols_no_h: Sequence[Chem.Mol],
    *,
    batch_size: int = 128,
) -> List[Dict[int, Dict[str, float]]]:
    """Predict per-carbon shifts, ensemble std, and radii for a list of RDKit Mols (no explicit Hs).

    Returns list aligned with `mols_no_h`: each item is `{carbon_atom_idx: {shift, fold_std, radius}}`.
    """
    n_mols = len(mols_no_h)
    results: List[Dict[int, Dict[str, float]]] = [{} for _ in range(n_mols)]
    if n_mols == 0:
        return results

    graphs = [featurize_mol_2d(m) for m in mols_no_h]
    dev = artifacts.device
    use_amp = dev.startswith("cuda")

    for start in range(0, n_mols, int(batch_size)):
        end = min(n_mols, start + int(batch_size))
        sub_g = graphs[start:end]
        batch = collate_graphs_2d(sub_g)
        batch = {k: v.to(dev, non_blocking=True) for k, v in batch.items()}

        fold_shifts: List[np.ndarray] = []
        fold_radii: List[np.ndarray] = []
        for model in artifacts.models:
            if use_amp:
                with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                    sh, rad = model(batch)
            else:
                sh, rad = model(batch)
            fold_shifts.append(sh.float().cpu().numpy())
            fold_radii.append(rad.float().cpu().numpy())

        sh_stack = np.stack(fold_shifts, axis=0)   # [F, total_atoms]
        rad_stack = np.stack(fold_radii, axis=0)   # [F, total_atoms]
        sh_mean = np.mean(sh_stack, axis=0)
        sh_std = np.std(sh_stack, axis=0) if sh_stack.shape[0] > 1 else np.zeros_like(sh_mean)
        rad_mean = np.mean(rad_stack, axis=0)

        offset = 0
        for local_i, g in enumerate(sub_g):
            na = int(g["atom_cat"].shape[0])
            mol_dict: Dict[int, Dict[str, float]] = {}
            for ci in g["carbon_idx"]:
                gi = offset + int(ci)
                mol_dict[int(ci)] = {
                    "shift": float(sh_mean[gi]),
                    "fold_std": float(sh_std[gi]),
                    "radius": float(rad_mean[gi]),
                }
            results[start + local_i] = mol_dict
            offset += na

    return results
