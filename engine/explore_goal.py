"""Explore V7 Track #5 — Persistent & Evolving Multi-Hop Goal State (G_t).

Maintains BOTH:
  - `G_0`: immutable original journey anchor (page title, H1, URL slug, filename hint)
  - `G_t`: cautiously evolved intent updated via `G_t = f(G_0, G_{t-1}, D_t, a_{t-1})`

Drift-rejection rules ensure an ad redirect, countdown locker, or generic file-host
interstitial ("Please Wait", "Your Download Is Ready") can NEVER overwrite the
established user goal, while legitimate directory-to-installer sharpening
(`Software Directory -> Video Editors -> Blender -> Blender 4.5 -> Windows Installer`)
accumulates specific product, version, and platform tokens.
"""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_VERSION_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)*\b", re.I)
_PLATFORM_TOKENS = frozenset({"windows", "win64", "win32", "macos", "osx", "dmg", "linux", "appimage", "deb", "rpm", "android", "apk", "x64", "arm64", "x86"})
_GENERIC_INTERSTITIAL_HINTS = (
    "please wait", "your download is ready", "free download", "preparing download",
    "redirecting", "just a moment", "checking your browser", "verify you are human",
    "countdown", "click here to continue", "file hosting", "upload files",
)
_AD_OR_REDIRECT_HOSTS = (
    "adfoc.us", "adf.ly", "ouo.io", "ouo.press", "linkvertise.com", "shrinkme.io",
    "doubleclick.net", "googlesyndication.com", "popads.net", "propellerads.com",
)
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "free", "download", "downloads", "file", "files",
    "index", "page", "home", "site", "official", "latest", "here", "click", "wait",
    "http", "https", "www", "com", "net", "org", "html", "htm", "php",
})


def _norm_host(url: str) -> str:
    try:
        h = (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") and h.count(".") >= 2 else h


def _url_slug_tokens(url: str) -> list[str]:
    try:
        path = urllib.parse.urlsplit(url).path or ""
    except ValueError:
        return []
    segs = [urllib.parse.unquote(s).lower() for s in path.split("/") if s]
    return [t for t in _TOKEN_RE.findall(" ".join(segs[-3:])) if t not in _STOPWORDS]


def _extract_tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall((text or "").lower()) if t not in _STOPWORDS]


def _is_generic_or_ad_page(url: str, title: str) -> bool:
    host = _norm_host(url)
    if any(host == ad or host.endswith("." + ad) for ad in _AD_OR_REDIRECT_HOSTS):
        return True
    low = (title or "").strip().lower()
    if not low:
        return False
    return any(hint in low for hint in _GENERIC_INTERSTITIAL_HINTS)


@dataclass
class EvolvingGoalState:
    """Tracks immutable hop-0 anchor G_0 alongside drift-guarded evolving intent G_t."""

    origin_url: str
    origin_host: str
    origin_title: str
    origin_tokens: tuple[str, ...]
    current_tokens: list[str] = field(default_factory=list)
    version_tokens: list[str] = field(default_factory=list)
    platform_tokens: list[str] = field(default_factory=list)
    hops_accepted: int = 0
    hops_rejected_drift: int = 0

    @classmethod
    def from_hop0(cls, url: str, page_title: str = "", h1_text: str = "", filename_hint: str = "") -> "EvolvingGoalState":
        host = _norm_host(url)
        raw = " ".join(p for p in (page_title, h1_text, filename_hint) if p).strip()
        toks = list(dict.fromkeys(_extract_tokens(raw) + _url_slug_tokens(url)))
        vers = list(dict.fromkeys(_VERSION_RE.findall(raw)))
        plats = [t for t in toks if t in _PLATFORM_TOKENS]
        return cls(
            origin_url=url,
            origin_host=host,
            origin_title=page_title.strip(),
            origin_tokens=tuple(toks[:24]),
            current_tokens=list(toks[:24]),
            version_tokens=vers[:6],
            platform_tokens=list(dict.fromkeys(plats))[:4],
        )

    def update(
        self,
        *,
        next_url: str,
        next_title: str = "",
        clicked_text: str = "",
        clicked_filename_hint: str = "",
    ) -> bool:
        """Cautiously evolve G_t -> G_{t+1}. Returns True if accepted, False if rejected as drift."""
        if _is_generic_or_ad_page(next_url, next_title):
            self.hops_rejected_drift += 1
            return False

        next_host = _norm_host(next_url)
        same_origin = bool(self.origin_host and (next_host == self.origin_host or next_host.endswith("." + self.origin_host)))
        cand_text = " ".join(p for p in (next_title, clicked_text, clicked_filename_hint) if p)
        new_toks = list(dict.fromkeys(_extract_tokens(cand_text) + _url_slug_tokens(next_url)))
        if not new_toks:
            self.hops_rejected_drift += 1
            return False

        cur_set = set(self.current_tokens)
        overlap = len(cur_set & set(new_toks))
        new_vers = _VERSION_RE.findall(cand_text)
        new_plats = [t for t in new_toks if t in _PLATFORM_TOKENS]

        # Accept update only when:
        #   1) Same-site refinement (directory -> product -> version -> installer), OR
        #   2) Cross-domain page that explicitly overlaps with existing goal tokens / clicked entity
        if not same_origin and overlap == 0 and not (clicked_filename_hint and _extract_tokens(clicked_filename_hint)):
            self.hops_rejected_drift += 1
            return False

        # Append new specific tokens without ever erasing origin anchor G_0
        for tok in new_toks:
            if tok not in cur_set and len(self.current_tokens) < 36:
                self.current_tokens.append(tok)
                cur_set.add(tok)
        for v in new_vers:
            if v not in self.version_tokens and len(self.version_tokens) < 8:
                self.version_tokens.append(v)
        for p in new_plats:
            if p not in self.platform_tokens and len(self.platform_tokens) < 6:
                self.platform_tokens.append(p)
        self.hops_accepted += 1
        return True

    def effective_query_text(self) -> str:
        """Return compact merged G_t string for feature extraction on hop t."""
        parts = list(dict.fromkeys(list(self.origin_tokens) + self.current_tokens + self.version_tokens + self.platform_tokens))
        return " ".join(parts[:32])

    def token_overlap(self, candidate_text: str) -> float:
        ctoks = set(_extract_tokens(candidate_text))
        gtoks = set(self.current_tokens)
        if not ctoks or not gtoks:
            return 0.0
        return len(ctoks & gtoks) / max(1.0, float(min(len(gtoks), 10)))
