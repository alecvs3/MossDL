"""Unified seed & leak-proof template-cluster harvester for MossDL Data Factory.

Ingests & cross-filters:
  1. MossDL `plugins/plugins_index.json` (real filehoster hard negatives)
  2. MossDL `benchmark/explore_corpus/corpus.json` (280 multi-archetype sites)
  3. MossDL `plugins/shortlink/catalog.json` (1,020 catalogued shortlinkers)
  4. Optional `scratch/bypass-shortlinks` (Unlicense: regex clusters + selector LFs + 17 CAPTCHA demos)
  5. Optional `scratch/adsbypasser` (BSD-3-Clause: pre-split file/image/link @domains)
  6. Optional `scratch/AdguardFilters` (GPL-3.0: STRICTLY offline seed/cluster discovery into
     gitignored `.data_factory/index.sqlite` — never copied into MossDL runtime code)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import DEFAULT_FACTORY_DIR, REPO_ROOT
from .store import DataFactoryStore, normalize_host

_ARCHETYPE_TO_PRIOR: dict[str, str] = {
    "official_installer": "direct_file_page",
    "git_release": "direct_file_page",
    "open_directory": "direct_file_page",
    "media_collection": "direct_file_page",
    "direct_mirror": "direct_file_page",
    "spa_download_card": "spa_needs_browser",
    "shortlink_to_supported_host": "monetized_ad_gate",
    "shortlink_to_unsupported_host": "monetized_ad_gate",
    "waf_multi_mirror_hub": "multi_mirror_hub",
    "countdown_post_locker": "countdown_post_locker",
    "js_blob_popup_iframe_shadow": "spa_needs_browser",
}
_OUTCOME_TO_PRIOR: dict[str, str] = {
    "captcha_gate": "captcha_challenge",
    "login_gate": "login_paywall_gate",
    "provider_handoff": "filehoster_ready",
    "multipart_package": "multi_mirror_hub",
}
_KNOWN_FILEHOSTER_EXTRAS: frozenset[str] = frozenset({
    "1fichier.com", "gofile.io", "mediafire.com", "buzzheavier.com", "krakenfiles.com",
    "modsfire.com", "modsbase.com", "sharemods.com", "upload.ee", "workupload.com",
    "pixeldrain.com", "fuckingfast.co", "mega.nz", "send.now", "katfile.com", "katfile.co",
    "uploadhaven.com", "uploadrar.com", "usersdrive.com", "ddownload.com", "rapidgator.net",
})
_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")


def expand_regex_hosts(expr: str, max_expand: int = 300) -> list[str]:
    """Expand compact JS regex host alternations like `(cutyion|cuttty).com|cutnet.net`."""
    raw = (expr or "").strip().strip("^$/")
    if not raw or " " in raw:
        return []
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in raw:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "|" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))

    found: set[str] = set()
    for part in parts:
        cleaned = part.replace("\\.", ".").strip("^$/")
        items = [cleaned]
        while True:
            nxt: list[str] = []
            changed = False
            for it in items:
                m = re.search(r"\(([^()]+)\)", it)
                if m:
                    changed = True
                    for alt in m.group(1).split("|"):
                        nxt.append(it[: m.start()] + alt + it[m.end() :])
                else:
                    nxt.append(it)
            items = nxt
            if not changed or len(items) > max_expand:
                break
        for it in items:
            h = normalize_host(it)
            if _DOMAIN_RE.match(h) and not re.search(r"\.\d+$", h):
                found.add(h)
    return sorted(found)


def _load_mossdl_plugin_hosts() -> set[str]:
    hosts = set(_KNOWN_FILEHOSTER_EXTRAS)
    idx_path = REPO_ROOT / "plugins" / "plugins_index.json"
    if not idx_path.is_file():
        return hosts
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
    except Exception:
        return hosts
    entries = data if isinstance(data, list) else data.get("plugins", [])
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        manifest = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else entry
        pid = str(manifest.get("id") or entry.get("dir") or "").lower()
        if pid in ("shortlink", "generic", "page", "media"):
            continue
        for key in ("domains", "hosts", "host_patterns"):
            for val in manifest.get(key) or []:
                raw = str(val).strip()
                if "*" in raw:
                    continue
                h = normalize_host(raw)
                if _DOMAIN_RE.match(h):
                    hosts.add(h)
    return hosts


def _sync_mossdl_internal(store: DataFactoryStore, real_hosters: set[str]) -> dict[str, int]:
    counts = {"plugins": 0, "corpus": 0, "catalog": 0}
    batch: list[dict[str, Any]] = []
    for host in sorted(real_hosters):
        batch.append({
            "url": f"https://{host}/",
            "source": "mossdl_plugins",
            "prior_class": "filehoster_ready",
            "template_cluster": f"hoster:{host}",
        })
        counts["plugins"] += 1

    corpus_path = REPO_ROOT / "benchmark" / "explore_corpus" / "corpus.json"
    if corpus_path.is_file():
        raw = json.loads(corpus_path.read_text(encoding="utf-8"))
        for entry in (raw.get("sites") if isinstance(raw, dict) else raw) or []:
            prior = _OUTCOME_TO_PRIOR.get(str(entry.get("expected_outcome") or "")) or _ARCHETYPE_TO_PRIOR.get(
                str(entry.get("archetype") or ""), "direct_file_page"
            )
            batch.append({
                "url": str(entry["url"]),
                "source": "mossdl_corpus",
                "prior_class": prior,
                "meta": {"archetype": entry.get("archetype"), "corpus_split": entry.get("split")},
            })
            counts["corpus"] += 1

    cat_path = REPO_ROOT / "plugins" / "shortlink" / "catalog.json"
    if cat_path.is_file():
        cat = json.loads(cat_path.read_text(encoding="utf-8"))
        for entry in cat.get("entries") or []:
            host = normalize_host(str(entry.get("host") or ""))
            if not _DOMAIN_RE.match(host):
                continue
            prior = "filehoster_ready" if host in real_hosters else "monetized_ad_gate"
            batch.append({
                "url": f"https://{host}/",
                "source": "mossdl_shortlink_catalog",
                "prior_class": prior,
                "meta": {"catalog_sources": entry.get("sources") or []},
            })
            counts["catalog"] += 1
    store.upsert_seeds_bulk(batch)
    return counts


def _sync_bypass_shortlinks(store: DataFactoryStore, repo_dir: Path, real_hosters: set[str]) -> dict[str, int]:
    counts = {"bs_handlers": 0, "bs_sites": 0, "bs_captcha_demos": 0}
    if not repo_dir.is_dir():
        return counts
    batch: list[dict[str, Any]] = []

    js_path = repo_dir / "Bypass_Shortlinks.user.js"
    if js_path.is_file():
        js = js_path.read_text(encoding="utf-8", errors="ignore")
        handler_re = re.compile(r"BypassedByBloggerPemula\(/([^/\n]+)/,\s*\(\)\s*=>\s*([^\n]{1,400})")
        for idx, m in enumerate(handler_re.finditer(js)):
            hosts = expand_regex_hosts(m.group(1))
            body = m.group(2)
            if not hosts:
                continue
            cluster = f"bs_tpl_{idx:03d}_{hashlib.sha1(hosts[0].encode()).hexdigest()[:6]}"
            selectors = re.findall(r"""(?:DoIfExists|ReadytoClick|waitForElm)\(\s*['"]([^'"]{2,80})['"]""", body)
            if "CaptchaDone" in body:
                prior = "captcha_challenge"
            elif "form[" in body or "'submit'" in body or '"submit"' in body:
                prior = "countdown_post_locker"
            else:
                prior = "monetized_ad_gate"
            for h in hosts:
                eff_prior = "filehoster_ready" if h in real_hosters else prior
                batch.append({
                    "url": f"https://{h}/",
                    "source": "bypass_shortlinks_js",
                    "prior_class": eff_prior,
                    "template_cluster": cluster,
                    "selector_hints": selectors[:6],
                })
                counts["bs_handlers"] += 1

    sup_path = repo_dir / "supported_sites.txt"
    if sup_path.is_file():
        for ln in sup_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            hosts = expand_regex_hosts(ln)
            if not hosts:
                continue
            cluster = f"bs_sup_{hashlib.sha1(hosts[0].encode()).hexdigest()[:8]}" if len(hosts) >= 2 else None
            for h in hosts:
                eff_prior = "filehoster_ready" if h in real_hosters else "monetized_ad_gate"
                batch.append({
                    "url": f"https://{h}/",
                    "source": "bypass_shortlinks_txt",
                    "prior_class": eff_prior,
                    "template_cluster": cluster,
                })
                counts["bs_sites"] += 1

    ref_path = repo_dir / "REFERENCES.md"
    if ref_path.is_file():
        ref_txt = ref_path.read_text(encoding="utf-8", errors="ignore")
        in_captcha_demo = False
        for ln in ref_txt.splitlines():
            if "CAPTCHA Demo pages" in ln:
                in_captcha_demo = True
                continue
            if in_captcha_demo and ln.startswith("### "):
                in_captcha_demo = False
            if in_captcha_demo and ln.strip().startswith("https://"):
                batch.append({
                    "url": ln.strip(),
                    "source": "bypass_shortlinks_captcha_demo",
                    "prior_class": "captcha_challenge",
                    "template_cluster": "captcha_demo_official",
                })
                counts["bs_captcha_demos"] += 1
    store.upsert_seeds_bulk(batch)
    return counts


def _sync_adsbypasser(store: DataFactoryStore, repo_dir: Path, real_hosters: set[str]) -> dict[str, int]:
    counts = {"ab_file": 0, "ab_image": 0, "ab_link": 0}
    sites_dir = repo_dir / "src" / "sites"
    if not sites_dir.is_dir():
        return counts
    batch: list[dict[str, Any]] = []
    cat_map = {"file": "filehoster_ready", "image": "direct_file_page", "link": "monetized_ad_gate"}
    for sub, prior in cat_map.items():
        sub_dir = sites_dir / sub
        if not sub_dir.is_dir():
            continue
        for f in sorted(sub_dir.glob("*.js")):
            txt = f.read_text(encoding="utf-8", errors="ignore")
            doms = sorted({normalize_host(m.group(1)) for m in re.finditer(r"@domain\s+([a-z0-9.-]+\.[a-z]{2,12})", txt, re.I)})
            cluster = f"ab_{sub}_{f.stem}" if len(doms) >= 2 else None
            for h in doms:
                if not _DOMAIN_RE.match(h):
                    continue
                eff_prior = "filehoster_ready" if h in real_hosters else prior
                batch.append({
                    "url": f"https://{h}/",
                    "source": f"adsbypasser_{sub}",
                    "prior_class": eff_prior,
                    "template_cluster": cluster,
                })
                counts[f"ab_{sub}"] += 1
    store.upsert_seeds_bulk(batch)
    return counts


def _sync_adguard_clusters_offline(store: DataFactoryStore, repo_dir: Path, real_hosters: set[str]) -> dict[str, int]:
    """Offline-only cluster/domain discovery from AdguardFilters (GPL-3.0; zero rules copied to runtime)."""
    counts = {"ag_clusters": 0, "ag_domains": 0}
    aab_path = repo_dir / "BaseFilter" / "sections" / "antiadblock.txt"
    if not aab_path.is_file():
        return counts
    batch: list[dict[str, Any]] = []
    seen_clusters: set[str] = set()
    for ln in aab_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not ln or ln.startswith("!"):
            continue
        doms: list[str] = []
        m_dom = re.search(r"domain=([a-z0-9.|~-]+)", ln, re.I)
        if m_dom:
            doms = [normalize_host(d.lstrip("~")) for d in m_dom.group(1).split("|") if "." in d]
        elif any(sep in ln for sep in ("##", "#%#", "#@#")):
            head = re.split(r"##|#%#|#@#", ln)[0]
            doms = [normalize_host(d.lstrip("~")) for d in head.split(",") if "." in d]
        valid = sorted({d for d in doms if _DOMAIN_RE.match(d)})
        if len(valid) < 5:
            continue
        is_adlinkfly = "app_vars.force_disable_adblock" in ln
        is_cuty = "cuttty.com" in valid or "cutynow.com" in valid
        if is_adlinkfly:
            cluster_id = "ag_adlinkfly_cluster"
        elif is_cuty:
            cluster_id = "ag_cuty_cluster"
        else:
            sig = hashlib.sha1(",".join(valid[:6]).encode("utf-8")).hexdigest()[:8]
            cluster_id = f"ag_aab_{sig}"
        if cluster_id in seen_clusters and not (is_adlinkfly or is_cuty):
            continue
        seen_clusters.add(cluster_id)
        counts["ag_clusters"] += 1
        # Prioritize high-signal rotating monetizer clusters (AdLinkFly, Cuty, and compact <=60-domain rings)
        if not (is_adlinkfly or is_cuty or len(valid) <= 60):
            continue
        for h in valid:
            eff_prior = "filehoster_ready" if h in real_hosters else "monetized_ad_gate"
            batch.append({
                "url": f"https://{h}/",
                "source": "adguard_offline_cluster",
                "prior_class": eff_prior,
                "template_cluster": cluster_id,
                "meta": {"offline_oracle": True, "cluster_size": len(valid)},
            })
            counts["ag_domains"] += 1
    store.upsert_seeds_bulk(batch)
    return counts


def sync_all_seeds(
    store: DataFactoryStore | None = None,
    scratch_dir: Path | None = None,
) -> dict[str, Any]:
    st = store or DataFactoryStore(DEFAULT_FACTORY_DIR)
    sc = scratch_dir or (REPO_ROOT / "scratch")
    real_hosters = _load_mossdl_plugin_hosts()
    report: dict[str, Any] = {}
    report["mossdl"] = _sync_mossdl_internal(st, real_hosters)
    report["bypass_shortlinks"] = _sync_bypass_shortlinks(st, sc / "bypass-shortlinks", real_hosters)
    report["adsbypasser"] = _sync_adsbypasser(st, sc / "adsbypasser", real_hosters)
    report["adguard_offline"] = _sync_adguard_clusters_offline(st, sc / "AdguardFilters", real_hosters)
    report["totals"] = st.stats()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync MossDL Data Factory seeds & template clusters.")
    parser.add_argument("action", choices=("sync", "stats"), default="sync", nargs="?")
    parser.add_argument("--factory-dir", type=Path, default=DEFAULT_FACTORY_DIR)
    args = parser.parse_args(argv)
    st = DataFactoryStore(args.factory_dir)
    if args.action == "sync":
        out = sync_all_seeds(st)
    else:
        out = st.stats()
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
