"""Explore V7 Track #13 — Smoothed Cross-Page Template & Boilerplate Detection.

Computes a privacy-conscious, local per-domain recurrence estimate with Laplace/Beta
smoothing:
    B_hat(u, d) = (k + alpha) / (n + alpha + beta)
where:
  - `k` is the number of distinct observed pages on domain `d` containing signature `u`
    (normalized destination URL, anchor text + dom_region, or asset path)
  - `n` is the total number of distinct observed pages on domain `d`
  - Cold-start guard: returns `0.0` (uninformative) whenever `n < 2`, because a single
    page cannot distinguish recurring boilerplate from unique page content.

Designed strictly as a **soft feature** (never a hard ban), since legitimate shared
installers, dependencies, or album-wide packages can also recur across pages.
"""
from __future__ import annotations

import hashlib
import sqlite3
import urllib.parse
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Iterable, Mapping, Sequence


def normalize_domain(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = (urllib.parse.urlsplit(raw).hostname or "").lower().strip(".")
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].strip(".")
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    return host


def candidate_signature(cand: Mapping[str, object]) -> str:
    """Privacy-preserving structural signature for cross-page recurrence matching."""
    url = str(cand.get("url") or cand.get("target_url") or "").strip()
    text = " ".join(str(cand.get("text") or "").strip().lower().split())[:80]
    region = str(cand.get("dom_region") or "").strip().lower()
    url_part = ""
    if url:
        try:
            sp = urllib.parse.urlsplit(url)
            url_part = f"{(sp.hostname or '').lower()}{sp.path.lower()}"
        except ValueError:
            url_part = url.lower()
    raw = f"{region}|{url_part}|{text}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def page_signature(page_url: str) -> str:
    try:
        sp = urllib.parse.urlsplit(page_url or "")
        canon = f"{(sp.hostname or '').lower()}{sp.path.lower()}"
    except ValueError:
        canon = str(page_url or "").lower()
    return hashlib.sha1(canon.encode("utf-8", errors="ignore")).hexdigest()[:16]


class BoilerplateTracker:
    """In-memory or SQLite-backed per-domain recurrence tracker (zero network I/O)."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        alpha: float = 0.5,
        beta: float = 2.0,
    ) -> None:
        self.alpha = float(alpha)
        self.beta = float(beta)
        self.db_path = Path(db_path) if db_path is not None else None
        self._domain_pages: dict[str, set[str]] = defaultdict(set)
        self._sig_pages: dict[tuple[str, str], set[str]] = defaultdict(set)
        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_db()

    def _init_db(self) -> None:
        assert self.db_path is not None
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS bp_pages (
                    domain TEXT NOT NULL,
                    page_sig TEXT NOT NULL,
                    PRIMARY KEY (domain, page_sig)
                );
                CREATE TABLE IF NOT EXISTS bp_sigs (
                    domain TEXT NOT NULL,
                    cand_sig TEXT NOT NULL,
                    page_sig TEXT NOT NULL,
                    PRIMARY KEY (domain, cand_sig, page_sig)
                );
                CREATE INDEX IF NOT EXISTS idx_bp_sigs_dom_cand ON bp_sigs(domain, cand_sig);
                """
            )

    def observe_page(self, page_url: str, candidates: Sequence[Mapping[str, object]]) -> None:
        dom = normalize_domain(page_url)
        if not dom:
            return
        psig = page_signature(page_url)
        csigs = {candidate_signature(c) for c in candidates}
        if self.db_path is None:
            self._domain_pages[dom].add(psig)
            for cs in csigs:
                self._sig_pages[(dom, cs)].add(psig)
            return
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            db.execute("INSERT OR IGNORE INTO bp_pages(domain, page_sig) VALUES(?, ?)", (dom, psig))
            db.executemany(
                "INSERT OR IGNORE INTO bp_sigs(domain, cand_sig, page_sig) VALUES(?, ?, ?)",
                [(dom, cs, psig) for cs in csigs],
            )

    def domain_pages_seen(self, page_url: str, *, exclude_current_page: bool = True) -> int:
        dom = normalize_domain(page_url)
        if not dom:
            return 0
        psig = page_signature(page_url)
        if self.db_path is None:
            pages = self._domain_pages.get(dom, set())
            return len(pages - {psig}) if exclude_current_page else len(pages)
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db:
            if exclude_current_page:
                row = db.execute("SELECT COUNT(*) FROM bp_pages WHERE domain=? AND page_sig!=?", (dom, psig)).fetchone()
            else:
                row = db.execute("SELECT COUNT(*) FROM bp_pages WHERE domain=?", (dom,)).fetchone()
            return int(row[0]) if row else 0

    def score_page(
        self,
        page_url: str,
        candidates: Sequence[Mapping[str, object]],
        *,
        exclude_current_page: bool = True,
    ) -> list[float]:
        """Return soft boilerplate recurrence score B_hat in [0, 1] for each candidate.

        Returns all `0.0` during cold start (fewer than 2 prior observed pages on `domain`).
        """
        dom = normalize_domain(page_url)
        if not dom or not candidates:
            return [0.0] * len(candidates)
        psig = page_signature(page_url)
        csigs = [candidate_signature(c) for c in candidates]

        if self.db_path is None:
            pages = self._domain_pages.get(dom, set())
            n_pages = len(pages - {psig}) if exclude_current_page else len(pages)
            if n_pages < 2:
                return [0.0] * len(candidates)
            out: list[float] = []
            denom = n_pages + self.alpha + self.beta
            for cs in csigs:
                sp = self._sig_pages.get((dom, cs), set())
                k = len(sp - {psig}) if exclude_current_page else len(sp)
                if k == 0:
                    out.append(0.0)
                else:
                    out.append(round((k + self.alpha) / denom, 5))
            return out

        with closing(sqlite3.connect(self.db_path, timeout=10)) as db:
            if exclude_current_page:
                n_pages = int(
                    db.execute(
                        "SELECT COUNT(*) FROM bp_pages WHERE domain = ? AND page_sig != ?",
                        (dom, psig),
                    ).fetchone()[0]
                )
            else:
                n_pages = int(
                    db.execute("SELECT COUNT(*) FROM bp_pages WHERE domain = ?", (dom,)).fetchone()[0]
                )
            if n_pages < 2:
                return [0.0] * len(candidates)
            denom = n_pages + self.alpha + self.beta
            uniq = list(set(csigs))
            counts: dict[str, int] = {}
            for start in range(0, len(uniq), 400):
                chunk = uniq[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                if exclude_current_page:
                    rows = db.execute(
                        f"SELECT cand_sig, COUNT(*) FROM bp_sigs WHERE domain = ? AND page_sig != ? AND cand_sig IN ({placeholders}) GROUP BY cand_sig",
                        [dom, psig, *chunk],
                    ).fetchall()
                else:
                    rows = db.execute(
                        f"SELECT cand_sig, COUNT(*) FROM bp_sigs WHERE domain = ? AND cand_sig IN ({placeholders}) GROUP BY cand_sig",
                        [dom, *chunk],
                    ).fetchall()
                for cs, cnt in rows:
                    counts[str(cs)] = int(cnt)
            return [
                0.0 if counts.get(cs, 0) == 0 else round((counts[cs] + self.alpha) / denom, 5)
                for cs in csigs
            ]
