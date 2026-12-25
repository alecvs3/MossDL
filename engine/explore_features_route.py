"""Explore V7.2 Track R1 — 16 Multi-Route, Anti-Loop & Anti-Trap O(n) Features.

Exact parity with `src-tauri/crates/transfer-core/src/transfer_core/explore_features_route.rs`.

Designed empirically from validation-split multi-hop failure forensics (never peeking at test):
  - Eliminates self-loops (`is_self_url`) and homepage logo traps (`is_site_root_url`)
  - Rewards hierarchical path drill-down (`path_depth_advances`) & release hubs (`is_release_hub_route`)
  - Separates deliverable binary/archive/media payloads (`is_deliverable_payload_ext`) from
    non-deliverable images/JSON/RSS (`is_nondeliverable_asset_ext`) and source tarballs (`is_source_archive_url`)
  - Flags FAQ/guide/blog/license/search traps (`is_help_guide_faq_legal`), empty/badge links
    (`is_empty_or_badge_link`), and footer/aside traps (`is_footer_or_aside_trap`)
  - Captures acquisition CTAs (`cta_acquire_verb`), interactive disclosures (`is_interactive_disclosure`),
    title-free URL product-token overlap (`url_product_token_overlap`), page-level direct-file context
    (`page_has_deliverable_ext`, `page_route_signal_ratio`), and visual box prominence (`bbox_prominence_rank`).
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any, Mapping, Sequence

ROUTE_FEATURE_NAMES: tuple[str, ...] = (
    "is_self_url",
    "is_site_root_url",
    "path_depth_advances",
    "is_help_guide_faq_legal",
    "is_deliverable_payload_ext",
    "is_nondeliverable_asset_ext",
    "is_source_archive_url",
    "is_release_hub_route",
    "cta_acquire_verb",
    "is_interactive_disclosure",
    "is_empty_or_badge_link",
    "url_product_token_overlap",
    "is_footer_or_aside_trap",
    "page_has_deliverable_ext",
    "page_route_signal_ratio",
    "bbox_prominence_rank",
)
ROUTE_FEATURE_COUNT = len(ROUTE_FEATURE_NAMES)

_TRACKING_QS = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref")
_LOCALE_ROOTS = frozenset({
    "", "/", "/en", "/en/", "/de", "/de/", "/fr", "/fr/", "/es", "/es/",
    "/it", "/it/", "/pt", "/pt/", "/ru", "/ru/", "/ja", "/ja/", "/zh", "/zh/",
    "/ko", "/ko/", "/home", "/home/", "/index.html", "/index.php",
})
_DELIVERABLE_EXTS = (
    ".zip", ".rar", ".7z", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".xz", ".bz2", ".gz",
    ".exe", ".msi", ".msix", ".dmg", ".pkg", ".deb", ".rpm", ".appimage", ".apk", ".ipa",
    ".iso", ".img", ".bin", ".run", ".jar", ".mcpack", ".mcaddon", ".scs", ".wad", ".pk3",
    ".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a",
    ".epub", ".cbz", ".cbr", ".torrent", ".001", ".r00", ".part1.rar",
)
_NONDELIVERABLE_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".avif",
    ".json", ".xml", ".rss", ".atom", ".css", ".js", ".mjs", ".map", ".txt", ".md", ".yaml", ".yml",
)
_SOURCE_ARCHIVE_URL_HINTS = (
    "/zipball/", "/tarball/", "/archive/refs/", "/archive/v", "/archive/master",
    "/archive/main", "/-/archive/", "source.zip", "src.zip", "-src.tar", "_src.tar",
)
_SOURCE_ARCHIVE_TEXT_HINTS = (
    "source code", "source .zip", "source (zip)", "source (tar", "source tarball", "source archive",
)
_HELP_TEXT_HINTS = (
    "how to download", "how to install", "install guide", "installation guide", "user guide",
    "tutorial", "faq", "frequently asked", "documentation", "changelog", "release notes",
    "privacy policy", "terms of service", "terms of use", "cookie policy", "contact us",
    "about us", "report abuse", "dmca", "cc by", "creative commons", "open data", "rss feed",
    "sign in", "log in", "login", "register", "create account", "forgot password",
)
_HELP_URL_HINTS = (
    "/faq", "/guide", "/tutorial", "/how-to", "/howto", "/blog/", "/wiki/", "/docs/",
    "/documentation", "/license", "/licenses/", "/privacy", "/terms", "/about", "/contact",
    "/search", "/forum", "/forums", "/changelog", "/support", "/help", "/dmca", "/login",
    "/signin", "/register", "/signup", "/account", "/rss", "/feed",
)
_BADGE_HOSTS = frozenset({
    "producthunt.com", "creativecommons.org", "twitter.com", "x.com", "facebook.com",
    "instagram.com", "linkedin.com", "discord.gg", "discord.com", "reddit.com",
    "youtube.com", "youtu.be", "twitch.tv", "patreon.com", "ko-fi.com",
    "opencollective.com", "buymeacoffee.com", "t.me", "tiktok.com", "pinterest.com",
    "mastodon.social", "bsky.app",
})
_RELEASE_HUB_HOSTS = frozenset({
    "github.com", "gitlab.com", "codeberg.org", "sourceforge.net", "modrinth.com",
    "curseforge.com", "flathub.org", "itch.io", "nexusmods.com", "gamebanana.com",
    "pypi.org", "crates.io", "f-droid.org", "apkmirror.com", "fosshub.com",
})
_RELEASE_HUB_BAD_SUBPATHS = (
    "/issues", "/pull", "/pulls", "/commit", "/commits", "/blob/", "/tree/", "/wiki",
    "/discussions", "/actions", "/security", "/stargazers", "/forks", "/sponsors", "/login",
    "/reactions", "/notifications",
)
_RELEASE_HUB_PATHS = (
    "/download", "/downloads", "/release", "/releases", "/files", "/builds", "/get-it",
    "/get/", "/setup", "/mirror", "/mirrors", "/getfile", "/addons", "/mods", "/blueprints",
    "/software", "/packages", "/installer", "/installers", "/nightly", "/stable",
)
_CTA_ACQUIRE_HINTS = (
    "download", "get it", "get set up", "get ", "install", "installer", "grab",
    "releases", "latest", "stable", "nightly", "mirror", "continue", "proceed",
    "next step", "unlock", "skip ad", "no thanks", "direct link", "free download",
    "create download", "generate link", "get link", "assets", "setup", "builds", "files",
)
_FOOTER_ASIDE_REGIONS = frozenset({"footer", "aside", "sidebar", "comments", "related"})
_URL_SLUG_STOP = frozenset({
    "www", "com", "org", "net", "io", "co", "uk", "de", "fr", "ru", "jp", "app", "dev",
    "site", "info", "me", "gg", "tv", "cc", "to", "st", "download", "downloads", "free",
    "get", "soft", "software", "index", "home", "page", "html", "htm", "php", "en", "us",
    "token", "num", "id", "file", "files", "view", "show", "posts", "post", "blog",
})
_TOK_RE = re.compile(r"[a-z0-9]{2,}")


def _strip_www(host: str) -> str:
    h = (host or "").strip().lower()
    if h.startswith("www.") and h.count(".") >= 2:
        return h[4:]
    return h


def _split_url(url: str) -> tuple[str, str, str]:
    s = (url or "").strip()
    if not s:
        return "", "", ""
    try:
        sp = urllib.parse.urlsplit(s)
    except ValueError:
        return "", "", ""
    host = _strip_www(sp.hostname or "")
    path = (sp.path or "/").lower()
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    qs = ""
    if sp.query:
        pairs = [
            (k.lower(), v.lower())
            for k, v in urllib.parse.parse_qsl(sp.query, keep_blank_values=True)
            if not any(k.lower().startswith(p) for p in _TRACKING_QS)
        ]
        pairs.sort()
        qs = urllib.parse.urlencode(pairs)
    return host, path, qs


def _cand_host_path_qs(c: Mapping[str, Any], page_host: str) -> tuple[str, str, str, str]:
    raw_url = str(c.get("url") or "").strip()
    if raw_url:
        h, p, q = _split_url(raw_url)
        return h, p, q, raw_url.lower()
    hh = _strip_www(str(c.get("href_host") or c.get("host") or ""))
    ps = str(c.get("href_path_shape") or "").strip().lower()
    if ps.startswith("javascript:"):
        return "", "", "", ps
    if ps and not ps.startswith("/"):
        ps = "/" + ps
    if len(ps) > 1 and ps.endswith("/"):
        ps = ps[:-1]
    if not hh and ps:
        hh = page_host
    return hh, ps or ("/" if hh else ""), "", f"{hh}{ps}"


def _url_product_tokens(page_url: str) -> set[str]:
    host, path, _ = _split_url(page_url)
    toks: set[str] = set()
    for part in _TOK_RE.findall(f"{host} {path}"):
        if part not in _URL_SLUG_STOP and not part.isdigit():
            toks.add(part)
            # Also split common compound prefix like "getlater" -> "later"
            if part.startswith("get") and len(part) >= 7:
                toks.add(part[3:])
    return toks


def _has_any_ext(text_or_path: str, exts: tuple[str, ...]) -> bool:
    s = text_or_path.lower()
    for ext in exts:
        if s.endswith(ext) or f"{ext}?" in s or f"{ext}&" in s or f"{ext} " in s:
            return True
    return False


def extract_route_features(
    candidates: Sequence[Mapping[str, Any]],
    *,
    source_url: str = "",
) -> list[list[float]]:
    """Compute the 16 R1 multi-route, anti-loop & anti-trap features in O(n)."""
    n = len(candidates)
    if n == 0:
        return []

    p_host, p_path, p_qs = _split_url(source_url)
    prod_tokens = _url_product_tokens(source_url)

    # First pass: per-candidate structural features & bbox areas for page-level broadcast
    per_cand: list[dict[str, Any]] = []
    areas: list[float] = []
    any_bbox = False

    for c in candidates:
        ch, cp, cq, raw_l = _cand_host_path_qs(c, p_host)
        text_raw = str(c.get("text") or "").strip()
        text_l = text_raw.lower()
        fn_l = str(c.get("filename_hint") or "").strip().lower()
        tag_l = str(c.get("tag") or "a").strip().lower()
        method_l = str(c.get("method") or "GET").strip().upper()
        reg_l = str(c.get("dom_region") or "").strip().lower()
        is_vis = bool(c.get("is_visible", True))
        is_dis = bool(c.get("is_disabled", False))
        bw = float(c.get("bbox_width") or 0.0)
        bh = float(c.get("bbox_height") or 0.0)
        area = max(0.0, bw * bh)
        if area > 1.0:
            any_bbox = True
        areas.append(area if is_vis else 0.0)

        is_js_href = raw_l.startswith("javascript:")
        has_real_target = bool(ch) and not is_js_href

        # 1. Self-loop URL
        is_self = 1.0 if (has_real_target and p_host and ch == p_host and cp == p_path and cq == p_qs) else 0.0
        # 2. Site root URL
        is_root = 1.0 if (has_real_target and cp in _LOCALE_ROOTS and not cq) else 0.0
        # 3. Path depth advances (same host, child path strictly deeper than current page)
        same_host = bool(p_host and ch == p_host)
        p_prefix = "/" if p_path in ("", "/") else (p_path + "/")
        depth_adv = 1.0 if (
            same_host
            and has_real_target
            and is_self == 0.0
            and cp.startswith(p_prefix)
            and len(cp) > len(p_prefix)
        ) else 0.0

        # 4. Help / Guide / FAQ / Blog / License / Search / Auth trap
        is_help = 1.0 if (
            any(h in text_l for h in _HELP_TEXT_HINTS)
            or any(h in cp for h in _HELP_URL_HINTS)
            or ch == "creativecommons.org"
        ) else 0.0

        # 5 & 6. Deliverable payload ext vs non-deliverable image/data/web ext
        probe_str = f"{cp} {fn_l} {text_l}"
        is_nondeliv = 1.0 if (_has_any_ext(cp, _NONDELIVERABLE_EXTS) or _has_any_ext(fn_l, _NONDELIVERABLE_EXTS)) else 0.0
        is_deliv = 1.0 if (
            is_nondeliv == 0.0
            and (_has_any_ext(cp, _DELIVERABLE_EXTS) or _has_any_ext(fn_l, _DELIVERABLE_EXTS) or _has_any_ext(text_l, _DELIVERABLE_EXTS))
        ) else 0.0

        # 7. Source code archive trap
        is_src = 1.0 if (
            any(h in cp for h in _SOURCE_ARCHIVE_URL_HINTS)
            or any(h in text_l for h in _SOURCE_ARCHIVE_TEXT_HINTS)
            or any(h in fn_l for h in ("-src.", "_src.", "source.zip", "source.tar"))
        ) else 0.0

        # 8. Release hub route (github/modrinth/flathub/sourceforge or /download /releases /files /get-it /setup)
        bad_hub_path = any(bp in cp for bp in _RELEASE_HUB_BAD_SUBPATHS)
        is_hub_host = (ch in _RELEASE_HUB_HOSTS) and (not bad_hub_path) and (is_src == 0.0)
        is_hub_path = any(rp in cp for rp in _RELEASE_HUB_PATHS) and (not bad_hub_path)
        is_rel_hub = 1.0 if ((is_hub_host or is_hub_path) and is_self == 0.0 and is_help == 0.0) else 0.0

        # 9. Acquisition / progression CTA verb (excluding help/guide phrases)
        cta_verb = 1.0 if (is_help == 0.0 and any(k in text_l for k in _CTA_ACQUIRE_HINTS)) else 0.0

        # 10. Interactive disclosure / button / POST / javascript continuation
        meaningful_txt = len(text_raw) >= 2 and text_raw not in ("×", "x", "X", "✕", "☰", "≡")
        is_inter = 1.0 if (
            is_vis
            and not is_dis
            and meaningful_txt
            and (tag_l in ("button", "summary") or method_l == "POST" or is_js_href or (not has_real_target and cta_verb > 0.5))
        ) else 0.0

        # 11. Empty anchor text or third-party social/badge/promo host
        is_empty_badge = 1.0 if (
            (len(text_raw) <= 1 and not fn_l)
            or (ch in _BADGE_HOSTS)
            or any(ch.endswith("." + bh_dom) for bh_dom in _BADGE_HOSTS)
        ) else 0.0

        # 12. Title-free URL product token overlap
        if prod_tokens:
            cand_toks = set(_TOK_RE.findall(f"{text_l} {ch} {cp} {fn_l}"))
            ov = len(prod_tokens & cand_toks) / float(len(prod_tokens))
        else:
            ov = 0.0

        # 13. Footer / aside trap
        is_foot_aside = 1.0 if reg_l in _FOOTER_ASIDE_REGIONS else 0.0

        base_sc = float(c.get("base_score") or 0.0)
        per_cand.append({
            "is_self": is_self,
            "is_root": is_root,
            "depth_adv": depth_adv,
            "is_help": is_help,
            "is_deliv": is_deliv,
            "is_nondeliv": is_nondeliv,
            "is_src": is_src,
            "is_rel_hub": is_rel_hub,
            "cta_verb": cta_verb,
            "is_inter": is_inter,
            "is_empty_badge": is_empty_badge,
            "ov": min(1.0, ov),
            "is_foot_aside": is_foot_aside,
            "is_vis": is_vis,
            "base_sc": base_sc,
            "reg_l": reg_l,
        })

    # Page-level broadcast features (14 & 15)
    page_has_deliv = 1.0 if any(
        d["is_deliv"] > 0.5 and d["is_src"] == 0.0 and d["is_foot_aside"] == 0.0 and d["is_vis"]
        for d in per_cand
    ) else 0.0

    top_order = sorted(range(n), key=lambda i: per_cand[i]["base_sc"], reverse=True)[:10]
    if top_order:
        route_top_cnt = sum(
            1 for i in top_order
            if (per_cand[i]["is_rel_hub"] > 0.5 or per_cand[i]["is_inter"] > 0.5)
            and per_cand[i]["is_deliv"] == 0.0
        )
        page_route_ratio = route_top_cnt / float(len(top_order))
    else:
        page_route_ratio = 0.0

    # Visual box prominence rank (16)
    if any_bbox and n > 1:
        sorted_areas = sorted(areas)
        bbox_ranks = []
        for a in areas:
            # Strict less + half ties, normalized to [0, 1]
            lt = sum(1 for x in sorted_areas if x < a - 1e-6)
            eq = sum(1 for x in sorted_areas if abs(x - a) <= 1e-6)
            bbox_ranks.append((lt + 0.5 * (eq - 1)) / float(n - 1))
    else:
        bbox_ranks = [0.5] * n

    out: list[list[float]] = []
    for i, d in enumerate(per_cand):
        out.append([
            d["is_self"],
            d["is_root"],
            d["depth_adv"],
            d["is_help"],
            d["is_deliv"],
            d["is_nondeliv"],
            d["is_src"],
            d["is_rel_hub"],
            d["cta_verb"],
            d["is_inter"],
            d["is_empty_badge"],
            float(d["ov"]),
            d["is_foot_aside"],
            page_has_deliv,
            float(page_route_ratio),
            float(bbox_ranks[i]),
        ])
    return out
