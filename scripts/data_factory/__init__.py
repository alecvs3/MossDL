"""MossDL Web Intelligence Data Factory (offline ML dataset & active-learning pipeline).

Stores compressed multimodal page/trajectory bundles in `n:/transfer/.data_factory/`
(gitignored) indexed by SQLite WAL (`index.sqlite`). Feeds zero-dependency Rust GBDT
models (M1 `page_state_gbdt`, M3 `follower_step_gbdt`, and peers).
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FACTORY_DIR = REPO_ROOT / ".data_factory"
SCHEMA_VERSION = 2

PAGE_STATES: tuple[str, ...] = (
    "direct_file_page",
    "filehoster_ready",
    "multi_mirror_hub",
    "monetized_ad_gate",
    "countdown_post_locker",
    "captcha_challenge",
    "waf_bot_block",
    "login_paywall_gate",
    "spa_needs_browser",
    "dead_or_non_download",
)

CAPTCHA_VENDORS: tuple[str, ...] = (
    "none",
    "cloudflare_turnstile",
    "hcaptcha",
    "recaptcha",
    "arkose_funcaptcha",
    "geetest",
    "cutcaptcha",
    "iconcaptcha",
    "altcha_pow",
    "friendly_captcha",
    "mtcaptcha",
    "custom_other",
)

DOWNLOAD_METHODS: tuple[str, ...] = (
    "direct_get",
    "post_form",
    "countdown_unlock",
    "js_xhr_blob",
    "accordion_tab_expand",
    "shadow_or_iframe",
    "multi_mirror_choice",
    "manual_ad_wall",
    "manual_captcha_waf",
    "manual_login_paywall",
    "none_dead",
)

V1_QUOTA_TARGETS: dict[str, int] = {
    "direct_file_page": 350,
    "filehoster_ready": 350,
    "multi_mirror_hub": 300,
    "monetized_ad_gate": 350,
    "captcha_challenge": 300,
    "waf_bot_block": 250,
    "countdown_post_locker": 200,
    "login_paywall_gate": 150,
    "spa_needs_browser": 150,
    "dead_or_non_download": 250,
}
