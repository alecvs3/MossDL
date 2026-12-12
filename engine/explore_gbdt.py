"""Compact, deterministic GBDT evaluator for Explore element ranking.

Loads the exact same `explore_ranker_model.json` embedded by Rust `explore_gbdt.rs`.
Exact parity with `src-tauri/crates/transfer-core/src/transfer_core/explore_gbdt.rs`.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from .explore_features import FEATURE_COUNT, FEATURE_NAMES

DEFAULT_MODEL_PATH = (
    Path(__file__).resolve().parent.parent
    / "src-tauri"
    / "crates"
    / "transfer-core"
    / "src"
    / "transfer_core"
    / "explore_ranker_model.json"
)


@dataclass(frozen=True)
class GbdtNode:
    feature: int
    threshold: float
    left: int
    right: int
    value: float


@dataclass
class GbdtTree:
    nodes: list[GbdtNode]
    expectations: list[float] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        n = len(self.nodes)
        exp = [0.0] * n
        for i in range(n - 1, -1, -1):
            node = self.nodes[i]
            if node.feature < 0 or node.left < 0 or node.right < 0:
                exp[i] = node.value
            else:
                lv = exp[node.left] if 0 <= node.left < n else node.value
                rv = exp[node.right] if 0 <= node.right < n else node.value
                exp[i] = 0.5 * (lv + rv)
        self.expectations = exp

    def eval(self, features: Sequence[float]) -> float:
        n = len(self.nodes)
        if n == 0:
            return 0.0
        idx = 0
        flen = len(features)
        for _ in range(n):
            node = self.nodes[idx]
            if node.feature < 0 or node.left < 0 or node.right < 0:
                return node.value
            fval = float(features[node.feature]) if 0 <= node.feature < flen else 0.0
            nxt = node.left if (math.isnan(fval) or fval <= node.threshold) else node.right
            if nxt < 0 or nxt >= n:
                return node.value
            idx = nxt
        return self.nodes[idx].value

    def accumulate_attribution(self, features: Sequence[float], lr: float, contribs: list[float]) -> None:
        n = len(self.nodes)
        if n == 0:
            return
        idx = 0
        flen = len(features)
        clen = len(contribs)
        for _ in range(n):
            node = self.nodes[idx]
            if node.feature < 0 or node.left < 0 or node.right < 0:
                return
            fidx = node.feature
            fval = float(features[fidx]) if 0 <= fidx < flen else 0.0
            nxt = node.left if (math.isnan(fval) or fval <= node.threshold) else node.right
            if nxt < 0 or nxt >= n:
                return
            if 0 <= fidx < clen:
                contribs[fidx] += lr * (self.expectations[nxt] - self.expectations[idx])
            idx = nxt


@dataclass
class GbdtModel:
    version: int
    feature_names: tuple[str, ...]
    base_score: float
    learning_rate: float
    trees: list[GbdtTree]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GbdtModel":
        version = int(data.get("version", 0))
        if version != 1:
            raise ValueError(f"unsupported gbdt model version: {version}")
        fnames = tuple(str(x) for x in (data.get("feature_names") or ()))
        if len(fnames) != FEATURE_COUNT or fnames != FEATURE_NAMES:
            raise ValueError("feature_names schema mismatch with explore_features.FEATURE_NAMES")
        trees = [
            GbdtTree(
                nodes=[
                    GbdtNode(
                        feature=int(nd["feature"]),
                        threshold=float(nd["threshold"]),
                        left=int(nd["left"]),
                        right=int(nd["right"]),
                        value=float(nd["value"]),
                    )
                    for nd in (t.get("nodes") or [])
                ]
            )
            for t in (data.get("trees") or [])
        ]
        return cls(
            version=version,
            feature_names=fnames,
            base_score=float(data.get("base_score", 0.0)),
            learning_rate=float(data.get("learning_rate", 0.1)),
            trees=trees,
        )

    @classmethod
    def from_json_str(cls, raw: str) -> "GbdtModel":
        return cls.from_dict(json.loads(raw))

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_MODEL_PATH) -> "GbdtModel":
        return cls.from_json_str(Path(path).read_text(encoding="utf-8"))

    def predict_raw(self, features: Sequence[float]) -> float:
        return self.base_score + self.learning_rate * sum(t.eval(features) for t in self.trees)

    def predict_score_0_100(self, features: Sequence[float]) -> int:
        raw = self.predict_raw(features)
        raw = -30.0 if raw < -30.0 else (30.0 if raw > 30.0 else raw)
        prob = 1.0 / (1.0 + math.exp(-raw))
        score = int(math.floor(prob * 100.0 + 0.5))
        return 0 if score < 0 else (100 if score > 100 else score)

    def explain_top_features(self, features: Sequence[float], k: int = 3) -> list[tuple[str, float]]:
        if k <= 0:
            return []
        contribs = [0.0] * len(self.feature_names)
        for tree in self.trees:
            tree.accumulate_attribution(features, self.learning_rate, contribs)
        pairs = [(name, val) for name, val in zip(self.feature_names, contribs) if abs(val) > 1e-12]
        pairs.sort(key=lambda item: (-abs(item[1]), item[0]))
        return pairs[:k]


@lru_cache(maxsize=1)
def default_model() -> GbdtModel:
    return GbdtModel.from_file(DEFAULT_MODEL_PATH)
