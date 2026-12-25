"""Explore V7 Multi-Head Decision Models (Tier S & Tier A, GPU-ready & Pure-Rust Exportable).

Tier S (`V7SetDecisionModel`, Rust artifact `version: 3`):
  - Shared 2-layer ISAB (M=16, d_model=48, n_heads=4) backbone over full uncropped pages
  - Page-level pooled embedding from final inducing tokens (`mean || max`, dim `2 * d_model`)
  - Page-level heads:
      * `head_answerable` : P(A = 1 | X) binary answerability / abstention logit
      * `head_page_state` : 5-class page state [direct_downloads, intermediate_nav, collection, verification_gate, no_useful_candidate]
  - Candidate-level heads:
      * `head_rank` : conditional ranking logit
      * `head_role` : 3-class [negative, payload, route_control]
      * `head_col`  : collection membership logit

Tier A (`V7TierAModel`):
  - Extends `V7SetDecisionModel` with:
      * 6-class Goal-Conditioned Document Role head (Track #11):
        [payload, route_control, supporting_help, decoration_media, nav_auth_promo, other_unknown]
      * Multi-Factor Utility Decomposition heads (Track #2):
        Relevance R_i, Action Utility A_i, Deliverability D_i -> Expected Utility U(a_i)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from benchmark.explore_corpus.v6_isab import ISABBlock

PAGE_STATES: tuple[str, ...] = (
    "direct_downloads",
    "intermediate_nav",
    "collection",
    "verification_gate",
    "no_useful_candidate",
)
PAGE_STATE_TO_IDX: dict[str, int] = {name: i for i, name in enumerate(PAGE_STATES)}

DOC_ROLES_6: tuple[str, ...] = (
    "payload",
    "route_control",
    "supporting_help",
    "decoration_media",
    "nav_auth_promo",
    "other_unknown",
)
DOC_ROLE_6_TO_IDX: dict[str, int] = {name: i for i, name in enumerate(DOC_ROLES_6)}


class V7SetDecisionModel(nn.Module):
    """Tier S ISAB model with page-level Answerability + Page-State heads + Candidate heads."""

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

        # Candidate heads
        self.head_rank = nn.Linear(d_model, 1)
        self.head_role = nn.Linear(d_model, 3)
        self.head_col = nn.Linear(d_model, 1)

        # Page-level heads from pooled final inducing tokens (mean || max -> 2 * d_model)
        self.page_proj = nn.Linear(d_model * 2, d_model)
        self.page_ln = nn.LayerNorm(d_model)
        self.head_answerable = nn.Linear(d_model, 1)
        self.head_page_state = nn.Linear(d_model, len(PAGE_STATES))

    def encode(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """Return candidate embeddings (B, N, D) and pooled page embedding (B, D)."""
        if x.ndim == 2:
            x = x.unsqueeze(0)
        h = F.gelu(self.ln0(self.in_proj(x)), approximate="tanh")
        last_ind = None
        for blk in self.blocks:
            B = h.shape[0]
            ind = blk.inducing_points.unsqueeze(0).expand(B, -1, -1)
            h_ind = blk.mab1(ind, h, kv_padding_mask=key_padding_mask)
            h = blk.mab2(h, h_ind, kv_padding_mask=None)
            last_ind = h_ind
        assert last_ind is not None
        p_mean = last_ind.mean(dim=1)
        p_max = last_ind.amax(dim=1)
        p_emb = F.gelu(self.page_ln(self.page_proj(torch.cat([p_mean, p_max], dim=-1))), approximate="tanh")
        return h, p_emb

    def forward(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> dict[str, torch.Tensor]:
        single = x.ndim == 2 or (x.ndim == 3 and x.shape[0] == 1 and key_padding_mask is None)
        h, p_emb = self.encode(x, key_padding_mask=key_padding_mask)
        rank = self.head_rank(h).squeeze(-1)
        role = self.head_role(h)
        col = self.head_col(h).squeeze(-1)
        ans = self.head_answerable(p_emb).squeeze(-1)
        pstate = self.head_page_state(p_emb)
        if single:
            return {
                "rank": rank.squeeze(0),
                "role": role.squeeze(0),
                "col": col.squeeze(0),
                "answerable": ans.squeeze(0),
                "page_state": pstate.squeeze(0),
            }
        return {
            "rank": rank,
            "role": role,
            "col": col,
            "answerable": ans,
            "page_state": pstate,
        }


class V7TierAModel(V7SetDecisionModel):
    """Tier A ISAB model adding 6-class Document Role taxonomy + Multi-Factor Utility heads."""

    def __init__(
        self,
        in_dim: int,
        d_model: int = 48,
        n_heads: int = 4,
        m_inducing: int = 16,
        dropout: float = 0.1,
    ):
        super().__init__(in_dim=in_dim, d_model=d_model, n_heads=n_heads, m_inducing=m_inducing, dropout=dropout)
        # Track #11: 6-class Goal-Conditioned Document Role head
        self.head_role6 = nn.Linear(d_model, len(DOC_ROLES_6))
        # Track #2: Multi-Factor Utility Decomposition heads
        self.head_relevance = nn.Linear(d_model, 1)      # R_i = P(matches goal | X)
        self.head_action_util = nn.Linear(d_model, 1)    # A_i = P(advances journey | X)
        self.head_deliverability = nn.Linear(d_model, 1) # D_i = P(direct/clean delivery | X)

    def forward(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> dict[str, torch.Tensor]:
        single = x.ndim == 2 or (x.ndim == 3 and x.shape[0] == 1 and key_padding_mask is None)
        h, p_emb = self.encode(x, key_padding_mask=key_padding_mask)
        out = {
            "rank": self.head_rank(h).squeeze(-1),
            "role": self.head_role(h),
            "col": self.head_col(h).squeeze(-1),
            "answerable": self.head_answerable(p_emb).squeeze(-1),
            "page_state": self.head_page_state(p_emb),
            "role6": self.head_role6(h),
            "relevance": self.head_relevance(h).squeeze(-1),
            "action_util": self.head_action_util(h).squeeze(-1),
            "deliverability": self.head_deliverability(h).squeeze(-1),
        }
        if single:
            return {k: v.squeeze(0) for k, v in out.items()}
        return out


class V7MultiRouteMoE(V7TierAModel):
    """V7.2 Mixture-of-Experts ISAB separating Payload Ranking from Intermediate-Route Navigation.

    Eliminates HTML <-> V5 negative transfer by routing candidate representations through
    specialized `head_payload_expert` and `head_route_expert` MLPs blended by a learned
    page-level `head_route_gate` (100% blind to dataset modality at inference time).
    """

    def __init__(
        self,
        in_dim: int,
        d_model: int = 48,
        n_heads: int = 4,
        m_inducing: int = 16,
        dropout: float = 0.1,
    ):
        super().__init__(in_dim=in_dim, d_model=d_model, n_heads=n_heads, m_inducing=m_inducing, dropout=dropout)
        self.head_route_gate = nn.Linear(d_model, 1)
        self.head_payload_expert = nn.Sequential(
            nn.Linear(d_model, d_model),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model, 1),
        )
        self.head_route_expert = nn.Sequential(
            nn.Linear(d_model, d_model),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model, 1),
        )

    def forward(
        self,
        x: torch.Tensor,
        key_padding_mask: torch.Tensor | None = None,
    ) -> dict[str, torch.Tensor]:
        single = x.ndim == 2 or (x.ndim == 3 and x.shape[0] == 1 and key_padding_mask is None)
        h, p_emb = self.encode(x, key_padding_mask=key_padding_mask)
        shared_rank = self.head_rank(h).squeeze(-1)
        payload_rank = self.head_payload_expert(h).squeeze(-1)
        route_rank = self.head_route_expert(h).squeeze(-1)
        route_gate_logit = self.head_route_gate(p_emb).squeeze(-1)  # (B,)
        g = torch.sigmoid(route_gate_logit).unsqueeze(-1)           # (B, 1)
        moe_rank = (1.0 - g) * payload_rank + g * route_rank + 0.25 * shared_rank

        out = {
            "rank": moe_rank,
            "shared_rank": shared_rank,
            "payload_rank": payload_rank,
            "route_rank": route_rank,
            "route_gate": route_gate_logit,
            "role": self.head_role(h),
            "col": self.head_col(h).squeeze(-1),
            "answerable": self.head_answerable(p_emb).squeeze(-1),
            "page_state": self.head_page_state(p_emb),
            "role6": self.head_role6(h),
            "relevance": self.head_relevance(h).squeeze(-1),
            "action_util": self.head_action_util(h).squeeze(-1),
            "deliverability": self.head_deliverability(h).squeeze(-1),
        }
        if single:
            return {k: v.squeeze(0) for k, v in out.items()}
        return out


def export_v7_to_rust_json(
    model: V7SetDecisionModel,
    mean: np.ndarray,
    std: np.ndarray,
    feat_names: list[str],
    out_path: Path,
    *,
    meta_combiner: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export trained V7SetDecisionModel to pure-Rust version-3 JSON schema."""
    sd = {k: v.detach().cpu().numpy().tolist() for k, v in model.state_dict().items()}
    payload: dict[str, Any] = {
        "version": 3,
        "arch": "isab_v7",
        "m_inducing": int(model.m_inducing),
        "d_model": int(model.d_model),
        "n_heads": int(model.n_heads),
        "page_states": list(PAGE_STATES),
        "feature_names": list(feat_names),
        "mean": mean.tolist(),
        "std": std.tolist(),
        "weights": sd,
    }
    if meta_combiner is not None:
        payload["meta_combiner"] = meta_combiner
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return payload
