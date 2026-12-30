//! Page-level guards, DOM extractors, countdown & adblock-wall detectors, and agree-checkbox JS
//! used by the Rust button follower.

use std::sync::OnceLock;

use regex::Regex;
use url::Url;

/// JS snippet evaluated in an isolated world to expand GitHub "Assets N" `<details>`
/// and extract visible interactive controls (including open shadow DOM).
pub const EXTRACT_CANDIDATES_JS: &str = r#"(() => {
  // Expand GitHub release Assets accordions so direct release files are visible.
  document.querySelectorAll('details').forEach(d => {
    const s = (d.querySelector('summary')?.innerText || '').trim();
    if (/^assets\b/i.test(s) && !d.open) { d.open = true; }
  });
  const out = [];
  const seen = new Set();
  const collect = (root, inShadow) => {
    const els = root.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button], [onclick]');
    for (const el of els) {
      if (seen.has(el)) continue;
      seen.add(el);
      const r = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      const visible = style.display !== 'none' && style.visibility !== 'hidden' && parseFloat(style.opacity || '1') > 0.05 && r.width > 0 && r.height > 0;
      const text = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '').replace(/\s+/g, ' ').trim().slice(0, 140);
      const href = el.tagName === 'A' ? (el.href || '') : (el.getAttribute('data-url') || el.getAttribute('data-href') || '');
      const form = el.closest('form');
      out.push({
        id: el.id || ('cand-' + out.length),
        tag: el.tagName.toLowerCase(),
        text,
        href,
        x: r.left + r.width / 2,
        y: r.top + r.height / 2,
        width: r.width,
        height: r.height,
        visible,
        disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
        in_shadow: inShadow,
        form_action: form ? (form.action || '') : ''
      });
      if (out.length >= 120) return;
    }
    for (const host of root.querySelectorAll('*')) {
      if (host.shadowRoot && out.length < 120) collect(host.shadowRoot, true);
    }
  };
  collect(document, false);
  return out;
})()"#;

/// JS snippet that checks terms/consent checkboxes ("I agree", "accept terms") before clicking download.
pub const AGREE_CHECKBOX_JS: &str = r#"(() => {
  let checked = 0;
  for (const cb of document.querySelectorAll('input[type=checkbox]')) {
    if (cb.checked || cb.disabled) continue;
    const label = (cb.closest('label')?.innerText || cb.parentElement?.innerText || cb.name || cb.id || '').toLowerCase();
    if (/(agree|accept|terms|confirm|consent|understand|robot|human)/.test(label)) {
      cb.click();
      checked++;
    }
  }
  return checked;
})()"#;

/// Detect adblock-lock overlay ("Please disable your ad blocker to continue").
pub fn detect_adblock_locked(html: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r"(?i)(disable\s+(?:your\s+)?ad\s*-?\s*block|ad\s*-?\s*blocker\s+detected|turn\s+off\s+(?:your\s+)?ad\s*-?\s*block|please\s+whitelist\s+(?:this\s+site|us))").unwrap()
    });
    re.is_match(html)
}

/// Detect monetized ad-gate interstitials (Linkvertise, LootLabs, Work.ink, AdMaven, etc.).
pub fn detect_monetized_ad_gate(url: &str, html: &str) -> Option<&'static str> {
    let host = Url::parse(url)
        .ok()
        .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
        .unwrap_or_default();
    let bare = host.trim_start_matches("www.");
    for gate_host in [
        "linkvertise.com",
        "link-target.net",
        "link-center.net",
        "direct-link.net",
        "loot-link.com",
        "lootdest.org",
        "lootlabs.gg",
        "work.ink",
        "sub2unlock.com",
        "boost.ink",
        "rekonise.com",
        "admaven.com",
    ] {
        if bare == gate_host || bare.ends_with(&format!(".{gate_host}")) {
            return Some("monetized_ad_gate");
        }
    }
    let lower = html.to_ascii_lowercase();
    if lower.contains("complete the following steps to unlock")
        || lower.contains("discover interesting articles")
            && lower.contains("free access with ads")
    {
        return Some("monetized_ad_gate");
    }
    None
}

/// Detect redirect onto a login / Cloudflare / CAPTCHA gate page.
pub fn detect_redirect_to_gate(start_url: &str, current_url: &str, html: &str) -> Option<&'static str> {
    let lower = html.to_ascii_lowercase();
    if lower.contains("cf-turnstile") || lower.contains("challenges.cloudflare.com") || lower.contains("just a moment...") {
        return Some("verification_gate");
    }
    if lower.contains("g-recaptcha") || lower.contains("h-captcha") {
        return Some("captcha_gate");
    }
    let cur_path = Url::parse(current_url).ok().map(|u| u.path().to_ascii_lowercase()).unwrap_or_default();
    let start_path = Url::parse(start_url).ok().map(|u| u.path().to_ascii_lowercase()).unwrap_or_default();
    if cur_path != start_path
        && (cur_path.contains("/login") || cur_path.contains("/signin") || cur_path.contains("/account/login"))
        && lower.contains("type=\"password\"")
    {
        return Some("login_gate");
    }
    None
}

/// Extract countdown timer seconds if the page displays a short wait ("Please wait 5 seconds").
pub fn detect_countdown_seconds(html: &str) -> Option<u64> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r"(?i)(?:please\s+wait|download\s+(?:will\s+)?(?:start|be\s+ready)\s+in|wait(?:ing)?\s+for)\s+(\d{1,2})\s*(?:sec(?:ond)?s?|s\b)").unwrap()
    });
    re.captures(html)
        .and_then(|c| c[1].parse::<u64>().ok())
        .filter(|s| *s > 0 && *s <= 45)
}

/// Detect whether clicking revealed a collection of >= 2 distinct file/host links on the page.
pub fn detect_collection_links(candidates: &[crate::follower::state::DomCandidate], page_url: &str) -> Vec<String> {
    let mut out = Vec::new();
    let page_base = page_url.split('#').next().unwrap_or(page_url);
    for c in candidates {
        let h = c.href.trim();
        if !h.starts_with("http") || h.split('#').next().unwrap_or(h) == page_base {
            continue;
        }
        if mossdl_file_types::is_file_link(h) && !out.contains(&h.to_string()) {
            out.push(h.to_string());
        }
    }
    out
}

/// Detect explicit server refusal status (403/404/410/429/5xx).
pub fn is_server_refusal(status: Option<u16>) -> bool {
    matches!(status, Some(403 | 404 | 410 | 429 | 500..=599))
}
