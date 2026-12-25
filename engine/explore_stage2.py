"""Stage-2 Post-Click Reranker & Per-Site Micro-Recipe Cache for Explore.

Strictly operates on post-click observed outcomes from `choice_presses.py` so
pre-click GBDT features (`context_v1`) remain completely uncontaminated.
"""

from __future__ import annotations

import threading
import time
import urllib.parse
from dataclasses import dataclass, replace
from typing import Any, Sequence

from .element_scorer import MatrixElement
from .host_capability import _host_key
from .telemetry import telemetry_bus

DEFAULT_RECIPE_TTL_SECONDS = 7200.0  # 2 hours


@dataclass(frozen=True)
class SiteMicroRecipe:
    host: str
    paths: tuple[tuple[str, ...], ...]
    expected_hosts: tuple[str, ...]
    updated_at: float


class SiteRecipeCache:
    """Thread-safe TTL cache of proven multi-step click paths per host."""

    def __init__(self, ttl_seconds: float = DEFAULT_RECIPE_TTL_SECONDS) -> None:
        self._ttl = max(1.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._recipes: dict[str, SiteMicroRecipe] = {}

    def get(self, url_or_host: str) -> SiteMicroRecipe | None:
        key = _host_key(url_or_host)
        if not key:
            return None
        now = time.monotonic()
        with self._lock:
            rec = self._recipes.get(key)
            if rec is None:
                return None
            if (now - rec.updated_at) > self._ttl:
                self._recipes.pop(key, None)
                return None
            return rec

    def remember(
        self,
        url_or_host: str,
        *,
        paths: Sequence[tuple[str, ...]],
        expected_hosts: Sequence[str],
    ) -> SiteMicroRecipe | None:
        key = _host_key(url_or_host)
        clean_paths = tuple(dict.fromkeys(tuple(p) for p in paths if p))
        clean_hosts = tuple(dict.fromkeys(h.lower().strip() for h in expected_hosts if h))
        if not key or not clean_paths:
            return None
        rec = SiteMicroRecipe(
            host=key,
            paths=clean_paths[:12],
            expected_hosts=clean_hosts[:12],
            updated_at=time.monotonic(),
        )
        with self._lock:
            self._recipes[key] = rec
        return rec

    def invalidate(self, url_or_host: str) -> None:
        key = _host_key(url_or_host)
        if not key:
            return
        with self._lock:
            self._recipes.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._recipes.clear()


site_recipe_cache = SiteRecipeCache()


def rerank_with_pressed_outcomes(
    scored_elements: list[MatrixElement],
    pressed_choices: Sequence[Any],
    *,
    page_url: str = "",
) -> list[MatrixElement]:
    """Stage-2 reranker: boost links verified by real post-click yields and record host recipe."""
    if not scored_elements or not pressed_choices:
        return scored_elements

    confirmed_urls: set[str] = set()
    recipe_paths: list[tuple[str, ...]] = []
    expected_hosts: list[str] = []
    for ch in pressed_choices:
        url = str(getattr(ch, "url", "") or "").strip()
        if url:
            confirmed_urls.add(url)
        path = tuple(str(step) for step in (getattr(ch, "path", ()) or ()) if str(step).strip())
        if path:
            recipe_paths.append(path)
        host = str(getattr(ch, "host", "") or "").strip()
        if host:
            expected_hosts.append(host)

    if page_url and recipe_paths:
        site_recipe_cache.remember(page_url, paths=recipe_paths, expected_hosts=expected_hosts)

    if not confirmed_urls:
        return scored_elements

    reranked: list[MatrixElement] = []
    boosted_count = 0
    for item in scored_elements:
        target = str(getattr(item, "target_url", "") or "").strip()
        if target in confirmed_urls:
            new_score = min(98, max(int(item.score) + 10, 88))
            reranked.append(replace(item, score=new_score, category="high_utility"))
            boosted_count += 1
        else:
            reranked.append(item)

    if boosted_count:
        reranked.sort(key=lambda e: (-int(e.score), str(e.id)))
        best_idx = 0
        reranked = [replace(e, is_best=(idx == best_idx)) for idx, e in enumerate(reranked)]
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:explore",
            tier="engine",
            message="[EXPLORE_STAGE2] reranked_with_pressed_outcomes",
            context={
                "url": page_url,
                "boosted": boosted_count,
                "recipe_paths": len(recipe_paths),
                "top_url": reranked[0].target_url[:120] if reranked else "",
            },
        )
    return reranked
