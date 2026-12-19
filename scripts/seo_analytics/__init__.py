"""MossDL SEO & Traffic Analytics collector, auditor, and interactive dashboard."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEBSITE_DIR = ROOT / "website"
DEFAULT_OUTPUT_DIR = ROOT / "scratch" / "seo-dashboard"
CLOUDFLARE_ACCOUNT_ID = "74699fe912649bc75e205075ca4dc1bf"
D1_DATABASE = "mossdl-campaign-stats"
GITHUB_REPO = "repos/alecvs3/MossDL"

__all__ = [
    "ROOT",
    "WEBSITE_DIR",
    "DEFAULT_OUTPUT_DIR",
    "CLOUDFLARE_ACCOUNT_ID",
    "D1_DATABASE",
    "GITHUB_REPO",
]
