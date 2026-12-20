"""Unit tests for MossDL SEO & Traffic Analytics collector, auditor, and HTML renderer."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WEBSITE_PRESENT = (ROOT / "website").is_dir()
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seo_analytics.audit import compute_audit, render_markdown_report  # noqa: E402
from seo_analytics.bing import collect_bing_stats  # noqa: E402
from seo_analytics.catalog import load_catalog, parse_comparisons, parse_hosts  # noqa: E402
from seo_analytics.collect import (  # noqa: E402
    _classify_release_asset,
    aggregate_stars_history,
    build_demo_dataset,
    collect_github,
    load_gsc_csvs,
)
from seo_analytics.extensions import (  # noqa: E402
    fetch_firefox_amo,
    load_cws_csvs,
    parse_amo_payload,
    parse_cws_html,
)
from seo_analytics.render_html import render_dashboard_html  # noqa: E402
from snapshot_github_daily import (  # noqa: E402
    build_snapshot_row,
    compute_github_deltas,
    upsert_history_jsonl,
)


@unittest.skipUnless(WEBSITE_PRESENT, "private website repo is not checked out")
class TestCatalogExtraction(unittest.TestCase):
    def test_comparisons_extracted(self) -> None:
        comps = parse_comparisons()
        slugs = {c["slug"] for c in comps}
        self.assertIn("compare", slugs)
        for expected in (
            "idm-alternative",
            "fdm-alternative",
            "jdownloader-alternative",
            "mister-download-manager-alternative",
            "ab-download-manager-alternative",
            "xdm-alternative",
            "motrix-alternative",
        ):
            self.assertIn(expected, slugs)
        self.assertEqual(len(comps), 8)

    def test_hosts_extracted_with_freshness_metadata(self) -> None:
        hosts = parse_hosts()
        by_slug = {h["slug"]: h for h in hosts}
        self.assertIn("guides", by_slug)
        self.assertIn("google-drive", by_slug)
        self.assertIn("datanodes", by_slug)
        self.assertIn("terabox", by_slug)
        self.assertIn("box", by_slug)
        for slug in ("google-drive", "datanodes", "terabox"):
            self.assertRegex(str(by_slug[slug]["checked_version"]), r"^\d+\.\d+\.\d+$")
        self.assertEqual(by_slug["google-drive"]["group"], "Cloud storage")

    def test_catalog_includes_release_and_missing_hosters(self) -> None:
        cat = load_catalog()
        self.assertTrue(cat["latest_release"]["version"])
        self.assertGreaterEqual(len(cat["missing_hosters"]), 1)


class TestAuditEngine(unittest.TestCase):
    @unittest.skipUnless(WEBSITE_PRESENT, "private website repo is not checked out")
    def test_stale_version_and_low_ctr_detection(self) -> None:
        cat = load_catalog()
        cat["latest_release"] = {"tag": "v0.3.3", "version": "0.3.3"}
        # Explicitly mark google-drive stale in synthetic catalog to test freshness detection
        for h in cat["hosts"]:
            if h["slug"] == "google-drive":
                h["checked_version"] = "0.2.1"
        synthetic = {
            "meta": {"collected_at": "2026-12-07T00:00:00+00:00", "mode": "live", "days": 30, "site": "mossdownloader.com"},
            "catalog": cat,
            "d1": {
                "campaign_clicks": [],
                "page_views_daily": [
                    {"day": "2026-12-06", "path": "/guides/google-drive/", "page_group": "host_guide",
                     "slug": "google-drive", "views": 400, "unique_visitors": 300, "desktop_views": 360, "windows_views": 300},
                    {"day": "2026-12-06", "path": "/idm-alternative/", "page_group": "compare",
                     "slug": "idm-alternative", "views": 250, "unique_visitors": 190, "desktop_views": 230, "windows_views": 200},
                    {"day": "2026-12-06", "path": "/guides/datanodes/", "page_group": "host_guide",
                     "slug": "datanodes", "views": 180, "unique_visitors": 135, "desktop_views": 165, "windows_views": 150},
                ],
                "site_daily_uniques": [{"day": "2026-12-06", "unique_visitors": 590}],
                "traffic_sources_daily": [
                    {"day": "2026-12-06", "page_group": "host_guide", "slug": "google-drive",
                     "channel": "organic_search", "referrer_host": "google.com", "utm_source": "", "utm_campaign": "", "visits": 320},
                    {"day": "2026-12-06", "page_group": "compare", "slug": "idm-alternative",
                     "channel": "ai_search", "referrer_host": "perplexity.ai", "utm_source": "", "utm_campaign": "", "visits": 80},
                ],
                "geo_os_daily": [],
                "conversion_events_daily": [
                    # google-drive: 400 views, 10 CTA clicks -> 2.5% CTR (high-traffic low-CTR target)
                    {"day": "2026-12-06", "source_group": "host_guide", "source_slug": "google-drive",
                     "event_type": "cta_download_page", "target": "/download/", "count": 10},
                    # idm-alternative: 250 views, 60 CTA clicks -> 24% CTR (winner)
                    {"day": "2026-12-06", "source_group": "compare", "source_slug": "idm-alternative",
                     "event_type": "cta_download_page", "target": "/download/", "count": 60},
                    {"day": "2026-12-06", "source_group": "compare", "source_slug": "idm-alternative",
                     "event_type": "installer_download", "target": "setup.exe", "count": 32},
                    # datanodes: 180 views, 36 CTA clicks -> 20% CTR
                    {"day": "2026-12-06", "source_group": "host_guide", "source_slug": "datanodes",
                     "event_type": "cta_download_page", "target": "/download/", "count": 36},
                    # micro-conversions
                    {"day": "2026-12-06", "source_group": "host_guide", "source_slug": "google-drive",
                     "event_type": "engaged_read", "target": "engaged_read", "count": 150},
                    {"day": "2026-12-06", "source_group": "compare", "source_slug": "idm-alternative",
                     "event_type": "engaged_read", "target": "engaged_read", "count": 95},
                    {"day": "2026-12-06", "source_group": "download", "source_slug": "download",
                     "event_type": "copy_pkg_cmd", "target": "winget", "count": 18},
                    {"day": "2026-12-06", "source_group": "download", "source_slug": "download",
                     "event_type": "copy_checksum", "target": "sha256", "count": 12},
                    {"day": "2026-12-06", "source_group": "download", "source_slug": "download",
                     "event_type": "faq_expand", "target": "smartscreen", "count": 27},
                ],
                "crawler_hits_daily": [
                    {"day": "2026-12-06", "bot": "Googlebot", "page_group": "compare", "slug": "idm-alternative", "hits": 5},
                ],
                "fleet_active_daily": [
                    {"day": "2026-12-06", "app_version": "0.3.3", "os": "windows", "arch": "x86_64", "unique_clients": 75, "check_count": 110},
                    {"day": "2026-12-06", "app_version": "0.3.3", "os": "macos", "arch": "aarch64", "unique_clients": 15, "check_count": 20},
                ],
            },
            "d1_status": {"mode": "live", "tables": {}, "warnings": []},
            "github": {
                "available": True,
                "releases": [{"tag": "v0.3.3", "windows": 100, "macos": 20, "linux": 10, "installer_downloads": 130, "extensions": 5}],
            },
        }
        audit = compute_audit(synthetic)
        hosts_by_slug = {h["slug"]: h for h in audit["hosts"]}
        comps_by_slug = {c["slug"]: c for c in audit["comparisons"]}
        self.assertTrue(hosts_by_slug["google-drive"]["is_stale"])
        self.assertFalse(hosts_by_slug["datanodes"]["is_stale"])
        self.assertEqual(hosts_by_slug["google-drive"]["cta_ctr_pct"], 2.5)
        self.assertEqual(hosts_by_slug["google-drive"]["unique_visitors"], 300)
        self.assertEqual(hosts_by_slug["google-drive"]["engaged_reads"], 150)
        self.assertEqual(hosts_by_slug["google-drive"]["engaged_rate_pct"], 50.0)
        self.assertEqual(comps_by_slug["idm-alternative"]["engaged_reads"], 95)
        self.assertEqual(comps_by_slug["idm-alternative"]["engaged_rate_pct"], 50.0)
        self.assertEqual(
            audit["micro_conversions"],
            {"engaged_read": 245, "copy_pkg_cmd": 18, "copy_checksum": 12, "faq_expand": 27},
        )
        self.assertEqual(audit["smartscreen_survival"]["windows_active_clients"], 75)
        self.assertEqual(audit["smartscreen_survival"]["windows_downloads"], 100)
        self.assertEqual(audit["smartscreen_survival"]["survival_pct"], 75.0)
        self.assertEqual(audit["smartscreen_survival"]["total_fleet_dau"], 90)
        self.assertEqual(audit["summary"]["total_unique_visitors"], 590)

        by_cat = audit["by_category"]
        self.assertEqual(by_cat["compare"]["views"], 250)
        self.assertEqual(by_cat["compare"]["uniques"], 190)
        self.assertEqual(by_cat["compare"]["cta_clicks"], 60)
        self.assertEqual(by_cat["compare"]["installers"], 32)
        self.assertEqual(by_cat["compare"]["conv_rate_pct"], 12.8)
        self.assertEqual(by_cat["host_guide"]["views"], 580)
        self.assertEqual(by_cat["host_guide"]["uniques"], 435)
        self.assertEqual(by_cat["host_guide"]["cta_clicks"], 46)

        categories = {o["category"] for o in audit["opportunities"]}
        self.assertIn("freshness", categories)
        self.assertIn("conversion", categories)
        self.assertIn("indexing", categories)
        self.assertTrue(any("Google Drive" in o["title"] and o["category"] == "conversion" for o in audit["opportunities"]))
        self.assertTrue(any("Winner to replicate" in o["title"] for o in audit["opportunities"]))

        md = render_markdown_report(synthetic, audit)
        self.assertIn("# MossDL SEO & Traffic Intelligence Report", md)
        self.assertIn("Unique Visitors", md)
        self.assertIn("## Category Conversion Summary", md)
        self.assertIn("Google Drive", md)


class TestHtmlRenderer(unittest.TestCase):
    def _assert_all_tabs_present(self, html_doc: str) -> None:
        self.assertIn("<!DOCTYPE html>", html_doc)
        self.assertIn("window.__SEO_DATA__", html_doc)
        for panel_id in (
            "panel-overview",
            "panel-comparisons",
            "panel-hosts",
            "panel-sources",
            "panel-funnel",
            "panel-crawlers",
        ):
            self.assertIn(f'id="{panel_id}"', html_doc)
        # Ensure zero external CDN scripts
        self.assertNotIn("https://cdn.", html_doc)
        self.assertNotIn("<script src=", html_doc)

    def _assert_scripts_parse(self, html_doc: str) -> None:
        scripts = re.findall(r"<script>([\s\S]*?)</script>", html_doc)
        self.assertGreaterEqual(len(scripts), 5)
        for idx, body in enumerate(scripts):
            proc = subprocess.run(
                ["node", "-e", "let s='';process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>new Function(s));"],
                input=body,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"JS syntax error in <script> #{idx}: {proc.stderr}")

    @unittest.skipUnless(WEBSITE_PRESENT, "private website repo is not checked out")
    def test_render_empty_live_mode(self) -> None:
        cat = load_catalog()
        empty_data = {
            "meta": {"collected_at": "2026-12-07T00:00:00+00:00", "mode": "live", "days": 90, "site": "mossdownloader.com"},
            "catalog": cat,
            "d1": {k: [] for k in (
                "campaign_clicks", "page_views_daily", "site_daily_uniques",
                "traffic_sources_daily", "referrer_details_daily", "geo_os_daily",
                "conversion_events_daily", "conversion_attribution_daily", "crawler_hits_daily",
            )},
            "d1_status": {"mode": "live", "tables": {}, "warnings": []},
            "github": {"available": False, "error": "Skipped", "stars_history": []},
            "gsc": {"queries": [], "pages": [], "files_loaded": []},
        }
        audit = compute_audit(empty_data)
        html_doc = render_dashboard_html(empty_data, audit)
        self._assert_all_tabs_present(html_doc)
        self._assert_scripts_parse(html_doc)
        self.assertIn("Live Telemetry", html_doc)
        self.assertIn("idm-alternative", html_doc)
        for el_id in (
            "chart-stars", "tbl-ref-details", "tbl-keywords", "tbl-gsc-queries",
            "chart-browsers", "chart-langs", "tbl-cat-conv", "tbl-attr-conv",
            "card-fleet", "card-extensions", "tbl-bing-queries", "tbl-gh-deltas", "card-micro",
        ):
            self.assertIn(f'id="{el_id}"', html_doc)
        self.assertIn("Engaged %", html_doc)

    @unittest.skipUnless(WEBSITE_PRESENT, "private website repo is not checked out")
    def test_render_demo_mode(self) -> None:
        demo = build_demo_dataset(days=30)
        gh = demo["github"]
        self.assertEqual(len(gh["stars_history"]), 30)
        self.assertEqual(gh["stars_history"][0]["total_stars"], 1)
        self.assertEqual(gh["stars_history"][-1]["total_stars"], 89)
        self.assertEqual(gh["stars"], 89)
        self.assertGreater(len(demo["d1"]["site_daily_uniques"]), 0)
        self.assertGreater(len(demo["d1"]["referrer_details_daily"]), 0)
        self.assertGreater(len(demo["d1"]["conversion_attribution_daily"]), 0)
        self.assertGreater(len(demo["gsc"]["queries"]), 0)

        dos = gh["downloads_by_os"]
        self.assertEqual(dos["windows"], dos["windows_exe"] + dos["windows_msi"])
        self.assertEqual(dos["windows"], gh["windows_installers"])
        self.assertEqual(dos["total_installers"], dos["windows"] + dos["macos"] + dos["linux"])
        self.assertEqual(sum(r["windows"] for r in gh["releases"]), dos["windows"])
        self.assertEqual(sum(r["macos"] for r in gh["releases"]), dos["macos"])
        self.assertEqual(sum(r["linux"] for r in gh["releases"]), dos["linux"])
        self.assertEqual(sum(r["installer_downloads"] for r in gh["releases"]), dos["total_installers"])
        self.assertEqual(sum(r["extensions"] for r in gh["releases"]), dos["extensions"])

        audit = compute_audit(demo)
        html_doc = render_dashboard_html(demo, audit)
        self._assert_all_tabs_present(html_doc)
        self._assert_scripts_parse(html_doc)
        self.assertIn("Demo Preview", html_doc)
        self.assertIn("PerplexityBot", html_doc)
        self.assertIn("Total Downloads by OS &amp; Release (GitHub Releases)", html_doc)
        self.assertIn('id="chart-gh-os"', html_doc)
        self.assertIn('id="tbl-gh-releases"', html_doc)
        self.assertIn('id="chart-stars"', html_doc)
        self.assertIn("r/software", html_doc)

        md = render_markdown_report(demo, audit)
        self.assertIn("## Downloads by OS & Release (GitHub Releases)", md)
        self.assertIn("## Category Conversion Summary", md)
        self.assertIn("| **All-Time Total** |", md)


class TestGitHubReleaseClassification(unittest.TestCase):
    def test_failed_snapshot_does_not_overwrite_metrics(self) -> None:
        import snapshot_github_daily as job
        with mock.patch.object(job, "collect_github", return_value={"available": False}), \
             mock.patch.object(job, "write_snapshot_to_d1") as write, \
             mock.patch.object(job, "upsert_history_jsonl") as local:
            self.assertEqual(job.run_cli([]), 1)
            write.assert_not_called()
            local.assert_not_called()

    def test_private_traffic_denied_preserves_public_metrics(self) -> None:
        def api(path="", **kwargs):
            if path.startswith("/traffic"):
                raise subprocess.CalledProcessError(1, "gh")
            return {"stargazers_count": 136} if not path else [[]]
        with mock.patch("seo_analytics.github._gh_api", side_effect=api), self.assertLogs(level="WARNING"):
            result = collect_github()
        self.assertTrue(result["available"])
        self.assertEqual(result["stars"], 136)
        self.assertEqual(result["views_14d"]["count"], -1)

    def test_limited_snapshot_preserves_prior_traffic(self) -> None:
        import sqlite3
        import snapshot_github_daily as job
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        row, _ = job.build_snapshot_row({"views_14d": {"count": 537}}, {})
        db.execute("CREATE TABLE github_daily_snapshots (day TEXT PRIMARY KEY, " +
                   ", ".join(f"{name} INTEGER NOT NULL" for name in row if name != "day") + ")")
        with mock.patch.object(job, "_d1_rest_execute", side_effect=lambda sql, vals, _: db.execute(sql, vals)):
            job.write_snapshot_to_d1(row, [], api_token="test")
            job.write_snapshot_to_d1(dict(row, stars=136, views_14d=-1), [], api_token="test")
        self.assertEqual(db.execute("SELECT stars, views_14d FROM github_daily_snapshots").fetchall(), [(136, 537)])

    def test_weekly_uses_prior_snapshot_and_excludes_partial_day(self) -> None:
        import json
        from seo_analytics.weekly import weekly_report
        data = {"meta": {"collected_at": "2026-12-19T02:00:00Z"},
                "github": {"available": True, "stars": 136},
                "d1": {"page_views_daily": [{"day": "2026-12-19", "views": 99},
                                            {"day": "2026-12-18", "views": 351}]}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertNotIn("| Stars |", weekly_report(data, root))
            (root / "2026-12-12.json").write_text(json.dumps({"github": {"available": True, "stars": 128}}))
            report = weekly_report(data, root)
        self.assertIn("| Stars | 128 | 136 | +8 |", report)
        self.assertIn("| 2026-12-18 | 351 | n/a", report)
        self.assertNotIn("| 2026-12-19 |", report)

    def test_asset_classifier(self) -> None:
        self.assertEqual(_classify_release_asset("MossDL_0.3.3_x64-setup.exe"), "windows_exe")
        self.assertEqual(_classify_release_asset("MossDL_0.3.3_x64_en-US.msi"), "windows_msi")
        self.assertEqual(_classify_release_asset("MossDL_0.3.3_aarch64.dmg"), "macos")
        self.assertEqual(_classify_release_asset("MossDL_0.3.3_amd64.AppImage"), "linux")
        self.assertEqual(_classify_release_asset("MossDL_0.3.3_amd64.deb"), "linux")
        self.assertEqual(_classify_release_asset("MossDL_0.3.3-1.x86_64.rpm"), "linux")
        self.assertEqual(_classify_release_asset("mossdl-chrome-extension.zip"), "extensions")
        self.assertEqual(_classify_release_asset("mossdl-firefox-extension.zip"), "extensions")
        self.assertEqual(_classify_release_asset("MossDL_0.3.3_x64-setup.exe.sig"), "other")
        self.assertEqual(_classify_release_asset("latest.json"), "other")
        self.assertEqual(_classify_release_asset("SHA256SUMS.txt"), "other")

    def test_collect_github_aggregates_downloads_by_os(self) -> None:
        fake_responses = {
            "": {"stargazers_count": 42, "forks_count": 5},
            "/traffic/views": {"count": 100, "uniques": 50},
            "/traffic/clones": {"count": 10, "uniques": 6},
            "/traffic/popular/referrers": [],
            "/traffic/popular/paths": [],
            "/stargazers?per_page=100": [[
                {"starred_at": "2026-12-01T09:00:00Z"},
                {"starred_at": "2026-12-01T15:30:00Z"},
                {"starred_at": "2026-12-03T18:00:00Z"},
            ]],
            "/releases?per_page=100": [[
                {
                    "tag_name": "v0.3.3",
                    "published_at": "2026-12-02T14:20:00Z",
                    "draft": False,
                    "assets": [
                        {"name": "MossDL_0.3.3_x64-setup.exe", "download_count": 100},
                        {"name": "MossDL_0.3.3_x64_en-US.msi", "download_count": 25},
                        {"name": "MossDL_0.3.3_aarch64.dmg", "download_count": 18},
                        {"name": "MossDL_0.3.3_amd64.AppImage", "download_count": 11},
                        {"name": "MossDL_0.3.3_amd64.deb", "download_count": 7},
                        {"name": "MossDL_0.3.3-1.x86_64.rpm", "download_count": 2},
                        {"name": "chrome-extension.zip", "download_count": 30},
                        {"name": "SHA256SUMS.txt", "download_count": 9},
                    ],
                },
                {
                    "tag_name": "v0.3.4-draft",
                    "published_at": "2026-12-05T00:00:00Z",
                    "draft": True,
                    "assets": [{"name": "MossDL_0.3.4_x64-setup.exe", "download_count": 999}],
                },
            ]],
        }
        with mock.patch("seo_analytics.github._gh_api", side_effect=lambda path="", **kw: fake_responses[path]):
            gh = collect_github()

        self.assertTrue(gh["available"])
        self.assertEqual(gh["windows_installers"], 125)
        self.assertEqual(gh["all_assets"], 202)
        self.assertEqual(
            gh["downloads_by_os"],
            {
                "windows_exe": 100,
                "windows_msi": 25,
                "windows": 125,
                "macos": 18,
                "linux": 20,
                "total_installers": 163,
                "extensions": 30,
                "other": 9,
            },
        )
        self.assertEqual(len(gh["releases"]), 1)
        self.assertEqual(
            gh["releases"][0],
            {
                "tag": "v0.3.3",
                "published_at": "2026-12-02",
                "windows_exe": 100,
                "windows_msi": 25,
                "windows": 125,
                "macos": 18,
                "linux": 20,
                "installer_downloads": 163,
                "extensions": 30,
            },
        )
        self.assertGreaterEqual(len(gh["stars_history"]), 3)
        self.assertEqual(gh["stars_history"][0], {"day": "2026-12-01", "new_stars": 2, "total_stars": 2})
        self.assertEqual(gh["stars_history"][1], {"day": "2026-12-02", "new_stars": 0, "total_stars": 2})
        self.assertEqual(gh["stars_history"][2], {"day": "2026-12-03", "new_stars": 1, "total_stars": 3})


class TestStarsAndGscHelpers(unittest.TestCase):
    def test_aggregate_stars_history_continuous(self) -> None:
        pages = [
            [{"starred_at": "2026-12-01T10:00:00Z"}, {"starred_at": "2026-12-01T11:00:00Z"}],
            [{"starred_at": "2026-12-04T08:00:00Z"}],
        ]
        hist = aggregate_stars_history(pages, today=date(2026, 12, 5))
        self.assertEqual(
            hist,
            [
                {"day": "2026-12-01", "new_stars": 2, "total_stars": 2},
                {"day": "2026-12-02", "new_stars": 0, "total_stars": 2},
                {"day": "2026-12-03", "new_stars": 0, "total_stars": 2},
                {"day": "2026-12-04", "new_stars": 1, "total_stars": 3},
                {"day": "2026-12-05", "new_stars": 0, "total_stars": 3},
            ],
        )
        self.assertEqual(aggregate_stars_history([]), [])

    def test_load_gsc_csvs_parses_queries_and_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gsc_dir = Path(tmp)
            (gsc_dir / "Queries.csv").write_text(
                "Top queries,Clicks,Impressions,CTR,Position\n"
                "idm alternative free,120,2400,5.0%,4.3\n"
                "mossdl,85,200,0.425,1.2\n",
                encoding="utf-8",
            )
            (gsc_dir / "Pages.csv").write_text(
                "Top pages,Clicks,Impressions,CTR,Position\n"
                "https://mossdownloader.com/idm-alternative/,140,3100,4.52%,4.8\n",
                encoding="utf-8",
            )
            res = load_gsc_csvs(gsc_dir)
            self.assertEqual(res["files_loaded"], ["Pages.csv", "Queries.csv"])
            self.assertEqual(len(res["queries"]), 2)
            self.assertEqual(res["queries"][0]["query"], "idm alternative free")
            self.assertEqual(res["queries"][0]["clicks"], 120)
            self.assertEqual(res["queries"][0]["ctr"], 5.0)
            self.assertEqual(res["queries"][1]["ctr"], 42.5)
            self.assertEqual(len(res["pages"]), 1)
            self.assertEqual(res["pages"][0]["position"], 4.8)

        missing = load_gsc_csvs(Path(tempfile.gettempdir()) / "mossdl-nonexistent-gsc-dir-test")
        self.assertEqual(missing, {"queries": [], "pages": [], "files_loaded": []})


class TestNewTelemetryModules(unittest.TestCase):
    def test_extensions_amo_and_cws_parsing(self) -> None:
        amo = parse_amo_payload({
            "average_daily_users": 148,
            "weekly_downloads": 72,
            "ratings": {"average": 4.85, "count": 19},
            "current_version": {"version": "0.3.3"},
        })
        self.assertTrue(amo["available"])
        self.assertEqual(amo["average_daily_users"], 148)
        self.assertEqual(amo["weekly_downloads"], 72)
        self.assertEqual(amo["average_rating"], 4.85)
        self.assertEqual(amo["rating_count"], 19)
        self.assertEqual(amo["current_version"], "0.3.3")

        cws = parse_cws_html('<div>MossDL Capture</div><span>1,240 users</span><script>{"ratingValue":"4.9","ratingCount":"27"}</script>')
        self.assertEqual(cws, {"users": 1240, "rating": 4.9, "rating_count": 27})

        with tempfile.TemporaryDirectory() as tmp:
            cws_dir = Path(tmp)
            (cws_dir / "cws_stats.csv").write_text(
                "Date,Weekly users,Installs\n"
                "2026-12-05,410,22\n"
                "2026-12-06,455,31\n",
                encoding="utf-8",
            )
            csv_res = load_cws_csvs(cws_dir)
            self.assertEqual(csv_res["users"], 455)
            self.assertEqual(csv_res["installs"], 53)
            self.assertEqual(csv_res["files_loaded"], ["cws_stats.csv"])

        with mock.patch("seo_analytics.firefox._fetch_text", side_effect=OSError("offline")):
            offline = fetch_firefox_amo()
            self.assertFalse(offline["available"])
            self.assertIn("offline", offline["error"])

    def test_bing_csv_parsing_and_empty_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bing_dir = Path(tmp)
            (bing_dir / "bing_queries.csv").write_text(
                "Query,Clicks,Impressions,CTR,Avg Position\n"
                "idm alternative free,92,1500,6.13%,3.7\n"
                "mossdl,48,120,40.0%,1.1\n",
                encoding="utf-8",
            )
            (bing_dir / "bing_pages.csv").write_text(
                "Page,Clicks,Impressions,CTR,Avg Position\n"
                "https://mossdownloader.com/idm-alternative/,110,1900,5.79%,4.0\n",
                encoding="utf-8",
            )
            res = collect_bing_stats(bing_dir, api_key="")
            self.assertEqual(res["source"], "csv")
            self.assertEqual(res["files_loaded"], ["bing_pages.csv", "bing_queries.csv"])
            self.assertEqual(res["queries"][0]["query"], "idm alternative free")
            self.assertEqual(res["queries"][0]["clicks"], 92)
            self.assertEqual(res["queries"][0]["position"], 3.7)
            self.assertEqual(len(res["pages"]), 1)

        empty = collect_bing_stats(Path(tempfile.gettempdir()) / "mossdl-nonexistent-bing-dir-test", api_key="")
        self.assertEqual(empty, {"source": "none", "queries": [], "pages": [], "files_loaded": []})

    def test_snapshot_github_deltas_and_history_upsert(self) -> None:
        snaps = [
            {"day": "2026-12-04", "stars": 80, "win_installers": 500, "mac_installers": 70, "linux_installers": 50, "ext_zips": 90, "views_14d": 1200, "unique_views_14d": 480, "amo_daily_users": 120},
            {"day": "2026-12-05", "stars": 85, "win_installers": 542, "mac_installers": 76, "linux_installers": 54, "ext_zips": 97, "views_14d": 1350, "unique_views_14d": 520, "amo_daily_users": 131},
            {"day": "2026-12-06", "stars": 89, "win_installers": 590, "mac_installers": 81, "linux_installers": 59, "ext_zips": 102, "views_14d": 1500, "unique_views_14d": 590, "amo_daily_users": 142},
        ]
        deltas = compute_github_deltas(snaps)
        self.assertEqual(len(deltas), 3)
        self.assertEqual(deltas[0]["new_stars"], 0)
        self.assertEqual(deltas[1]["new_stars"], 5)
        self.assertEqual(deltas[1]["new_win_dls"], 42)
        self.assertEqual(deltas[1]["new_mac_dls"], 6)
        self.assertEqual(deltas[1]["new_linux_dls"], 4)
        self.assertEqual(deltas[1]["new_ext_zips"], 7)
        self.assertEqual(deltas[2]["new_stars"], 4)
        self.assertEqual(deltas[2]["new_win_dls"], 48)
        self.assertEqual(deltas[2]["views_14d"], 1500)

        gh_mock = {
            "stars": 89, "forks": 14,
            "views_14d": {"count": 1500, "uniques": 590},
            "clones_14d": {"count": 90, "uniques": 44},
            "downloads_by_os": {"windows": 590, "macos": 81, "linux": 59, "extensions": 102},
            "referrers": [{"referrer": "reddit.com", "count": 120, "uniques": 65}],
        }
        ext_mock = {"firefox_amo": {"average_daily_users": 142, "weekly_downloads": 64}}
        snap, refs = build_snapshot_row(gh_mock, ext_mock, day="2026-12-06")
        self.assertEqual(snap["win_installers"], 590)
        self.assertEqual(snap["amo_daily_users"], 142)
        self.assertEqual(refs, [{"day": "2026-12-06", "referrer": "reddit.com", "views": 120, "uniques": 65}])

        with tempfile.TemporaryDirectory() as tmp:
            hist_path = Path(tmp) / "history.jsonl"
            upsert_history_jsonl(snaps[0], [], history_path=hist_path)
            upsert_history_jsonl(snap, refs, history_path=hist_path)
            # Upserting same day should replace, not duplicate
            snap_updated = {**snap, "stars": 91}
            rows = upsert_history_jsonl(snap_updated, refs, history_path=hist_path)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1]["stars"], 91)


if __name__ == "__main__":
    unittest.main()
