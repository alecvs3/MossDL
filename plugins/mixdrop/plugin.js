// Sandboxed QuickJS (rquickjs) Mixdrop resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

// Adverts on the page carry videos too.
const MIXDROP_FILE = /^(?:https?:)?\/\/[^/]*(?:mxcontent|mixdr|mdy48|delivery)/i;

function extractMixdropVideo(text) {
  if (!text) return null;
  const m =
    text.match(/<video[^>]*\bsrc\s*=\s*["']([^"']+)["']/i) ||
    text.match(/<source[^>]*\bsrc\s*=\s*["']([^"']+)["']/i) ||
    text.match(/MDCore\.wurl\s*=\s*["']([^"']+)["']/) ||
    text.match(/(?:wurl|surl)\s*=\s*["']([^"']+)["']/) ||
    text.match(/(https?:\/\/[^"'\s<>]+\.mp4(?:\?[^"'\s<>]*)?)/i);
  if (!m) return null;
  let direct = unescapeHtml(m[1]).trim();
  if (!direct || /^blob:/i.test(direct) || !MIXDROP_FILE.test(direct)) return null;
  if (direct.indexOf("//") === 0) direct = "https:" + direct;
  return direct;
}

function buildMixdropItem(inputUrl, direct, referer, ua, name) {
  const parts = direct.split("?")[0].split("/").filter(Boolean);
  let fname = parts.length ? parts[parts.length - 1] : "video.mp4";
  try { fname = decodeURIComponent(fname); } catch (_) {}
  if (name) fname = name;
  else if (fname.indexOf(".") === -1) fname = fname + ".mp4";
  const hdrs = { Referer: referer || inputUrl };
  if (ua) hdrs["User-Agent"] = ua;
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      headers: hdrs,
      accept_ranges: true,
    }],
  };
}

function tryBrowserSolve(pageUrl, inputUrl) {
  if (!browser.available()) return null;
  try {
    const solved = browser.solve(pageUrl, {
      solve_turnstile: true,
      wait_ms: 3500,
      timeout_ms: 25000,
      click_selector: "a.download-btn, .vjs-big-play-button, video, #player",
    });
    let direct = (solved.downloads && solved.downloads[0]) || null;
    if (!direct && solved.json_urls && solved.json_urls.length) {
      for (let i = 0; i < solved.json_urls.length; i++) {
        const u = solved.json_urls[i];
        if (MIXDROP_FILE.test(u)) {
          direct = u;
          break;
        }
      }
    }
    if (!direct && solved.html) {
      direct = extractMixdropVideo(solved.html);
    }
    if (direct) {
      if (direct.indexOf("//") === 0) direct = "https:" + direct;
      const shown = html.selectOne(solved.html || "", ".download-top .title b[title]");
      const name = solved.filename || (shown && shown.attrs && shown.attrs.title) || null;
      return buildMixdropItem(inputUrl, direct, solved.url || pageUrl, solved.user_agent, name);
    }
  } catch (_) {}
  return null;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "mixdrop", message: "Mixdrop video not found" };
  }
  const pageUrl = resp.url || inputUrl;
  if (resp.challenge) {
    const solvedRes = tryBrowserSolve(pageUrl, inputUrl);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "mixdrop",
      kind: resp.challenge.kind || "browser_session",
      page_url: pageUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const direct = extractMixdropVideo(text);
  if (!direct) {
    const solvedRes = tryBrowserSolve(pageUrl, inputUrl);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "mixdrop",
      kind: "browser_session",
      page_url: pageUrl,
      site_key: null,
      reason: "mixdrop_js_player_requires_browser",
    };
  }
  return buildMixdropItem(inputUrl, direct, pageUrl, null);
}
