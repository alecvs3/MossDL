"""Inducing-Point Set Attention Ranker (ISAB, O(2 N M d)) with bit-exact Rust JSON export.

Matches `SetAttentionModel` (`version: 2`, `arch: "isab"`) in
`src-tauri/crates/transfer-core/src/transfer_core/explore_set_ranker.rs` bit-for-bit.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F


class MABBlock(nn.Module):
    """Pre-LN Multihead Attention Block (Q attends to KV) + Pre-LN GELU FFN."""

    def __init__(self, d_model: int = 48, n_heads: int = 4, dropout: float = 0.1):
        super().__init__()
        assert d_model % n_heads == 0
        self.d_model = d_model
        self.n_heads = n_heads
        self.h_dim = d_model // n_heads

        self.norm_q = nn.LayerNorm(d_model)
        self.norm_kv = nn.LayerNorm(d_model)
        self.q_proj = nn.Linear(d_model, d_model)
        self.k_proj = nn.Linear(d_model, d_model)
        self.v_proj = nn.Linear(d_model, d_model)
        self.out_proj = nn.Linear(d_model, d_model)
        self.attn_drop = nn.Dropout(dropout)

        self.norm_ff = nn.LayerNorm(d_model)
        self.linear1 = nn.Linear(d_model, d_model * 2)
        self.linear2 = nn.Linear(d_model * 2, d_model)
        self.ff_drop = nn.Dropout(dropout)

    def forward(
        self,
        q_in: torch.Tensor,
        kv_in: torch.Tensor,
        kv_padding_mask: torch.Tensor | None = None,
    ) -> torch.Tensor:
        # q_in: (B, Nq, D), kv_in: (B, Nkv, D), kv_padding_mask: (B, Nkv) True=masked
        B, Nq, D = q_in.shape
        Nkv = kv_in.shape[1]

        qn = self.norm_q(q_in)
        kvn = self.norm_kv(kv_in)

        q = self.q_proj(qn).view(B, Nq, self.n_heads, self.h_dim).transpose(1, 2)    # (B, H, Nq, Hd)
        k = self.k_proj(kvn).view(B, Nkv, self.n_heads, self.h_dim).transpose(1, 2)  # (B, H, Nkv, Hd)
        v = self.v_proj(kvn).view(B, Nkv, self.n_heads, self.h_dim).transpose(1, 2)  # (B, H, Nkv, Hd)

        attn_mask: torch.Tensor | None = None
        if kv_padding_mask is not None:
            # Broadcast (B, 1, 1, Nkv): True=keep for F.scaled_dot_product_attention bool mask
            attn_mask = ~kv_padding_mask.unsqueeze(1).unsqueeze(2)

        drop_p = self.attn_drop.p if self.training else 0.0
        ctx = F.scaled_dot_product_attention(q, k, v, attn_mask=attn_mask, dropout_p=drop_p)
        ctx = ctx.transpose(1, 2).contiguous().view(B, Nq, D)
        out = q_in + self.attn_drop(self.out_proj(ctx))

        ff = self.linear2(self.ff_drop(F.gelu(self.linear1(self.norm_ff(out)), approximate="tanh")))
        return out + self.ff_drop(ff)


class ISABBlock(nn.Module):
    """Inducing-Point Set Attention Block: H = MAB1(I, X), Z = MAB2(X, H)."""

    def __init__(self, d_model: int = 48, n_heads: int = 4, m_inducing: int = 16, dropout: float = 0.1):
        super().__init__()
        self.m_inducing = m_inducing
        self.inducing_points = nn.Parameter(torch.empty(m_inducing, d_model))
        nn.init.xavier_uniform_(self.inducing_points)
        self.mab1 = MABBlock(d_model=d_model, n_heads=n_heads, dropout=dropout)
        self.mab2 = MABBlock(d_model=d_model, n_heads=n_heads, dropout=dropout)

    def forward(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> torch.Tensor:
        B = x.shape[0]
        ind = self.inducing_points.unsqueeze(0).expand(B, -1, -1)
        h_ind = self.mab1(ind, x, kv_padding_mask=key_padding_mask)
        return self.mab2(x, h_ind, kv_padding_mask=None)


class ISABSetRanker(nn.Module):
    """2-layer ISAB Listwise Neural Ranker with multi-task Rank + Role + Collection heads."""

    def __init__(
        self,
        in_dim: int,
        d_model: int = 48,
        n_heads: int = 4,
        m_inducing: int = 16,
        dropout: float = 0.1,
    ):
        super().__init__()
        self.in_dim = in_dim
        self.d_model = d_model
        self.n_heads = n_heads
        self.m_inducing = m_inducing
        self.in_proj = nn.Linear(in_dim, d_model)
        self.ln0 = nn.LayerNorm(d_model)
        self.blocks = nn.ModuleList([
            ISABBlock(d_model=d_model, n_heads=n_heads, m_inducing=m_inducing, dropout=dropout)
            for _ in range(2)
        ])
        self.head_rank = nn.Linear(d_model, 1)
        self.head_role = nn.Linear(d_model, 3)
        self.head_col = nn.Linear(d_model, 1)

    def forward(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        single = x.ndim == 2 or (x.ndim == 3 and x.shape[0] == 1 and key_padding_mask is None)
        if x.ndim == 2:
            x = x.unsqueeze(0)
        h = F.gelu(self.ln0(self.in_proj(x)), approximate="tanh")
        for blk in self.blocks:
            h = blk(h, key_padding_mask=key_padding_mask)
        rank = self.head_rank(h).squeeze(-1)
        role = self.head_role(h)
        col = self.head_col(h).squeeze(-1)
        if single:
            return rank.squeeze(0), role.squeeze(0), col.squeeze(0)
        return rank, role, col


def export_isab_to_rust_json(
    model: ISABSetRanker,
    mean: np.ndarray,
    std: np.ndarray,
    feat_names: list[str],
    out_path: Path,
    *,
    meta_combiner: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export trained ISABSetRanker weights to version-2 pure-Rust JSON schema."""
    sd = {k: v.detach().cpu().numpy().tolist() for k, v in model.state_dict().items()}
    payload: dict[str, Any] = {
        "version": 2,
        "arch": "isab",
        "m_inducing": int(model.m_inducing),
        "d_model": int(model.d_model),
        "n_heads": int(model.n_heads),
        "feature_names": list(feat_names),
        "mean": mean.tolist(),
        "std": std.tolist(),
        "weights": sd,
    }
    if meta_combiner is not None:
        payload["meta_combiner"] = meta_combiner
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return payload
