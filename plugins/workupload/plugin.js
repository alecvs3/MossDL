// Sandboxed QuickJS (rquickjs) Workupload resolver.
const CAPTCHA_RE = /(?:are\s+you\s+a\s+human|checking\s+that\s+you\s+are\s+not\s+a\s+robot|url:\s*["']\/puzzle["']|cf-turnstile|h-captcha|g-recaptcha)/i;
const PASSWORD_RE = /(?:<input[^>]+type=["']password["']|name=["']password["']|enter\s+password|passwort\s+eingeben)/i;
const OFFLINE_RE = /(?:file\s+not\s+found|archive\s+not\s+found|not\s+available\s+anymore|has\s+been\s+(?:deleted|removed)|file\s+was\s+deleted|404\s+not\s+found)/i;

function parseHumanSize(s) {
  const m = String(s || "").trim().match(/^([\d.]+)\s*(B|KB|MB|GB|TB)$/i);
  if (!m) return null;
  const val = parseFloat(m[1]);
  const unit = m[2].toUpperCase();
  const mult = { B: 1, KB: 1024, MB: 1048576, GB: 1073741824, TB: 1099511627776 };
  return Math.round(val * (mult[unit] || 1));
}

function checkGate(resp, fallbackUrl) {
  if (!resp) return null;
  const body = resp.body || "";
  const pageUrl = resp.url || fallbackUrl;
  if (resp.status === 404 || resp.status === 410 || OFFLINE_RE.test(body)) {
    return { outcome: "not_found", provider: "workupload", message: "Workupload file not found" };
  }
  if (resp.status === 429 || resp.status === 509) {
    return { outcome: "rate_limited", provider: "workupload", message: "Workupload rate limited" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "workupload",
      kind: resp.challenge.kind || "browser_session",
      page_url: pageUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "Workupload requires human verification",
    };
  }
  if (CAPTCHA_RE.test(body)) {
    const kind = /cf-turnstile/i.test(body) ? "turnstile" : "browser_session";
    return {
      outcome: "needs_captcha",
      provider: "workupload",
      kind: kind,
      page_url: pageUrl,
      site_key: null,
      reason: "Workupload requires human verification",
    };
  }
  return null;
}

function tryBrowserSolve(pageUrl, fileId, inputUrl, filename, size) {
  if (!browser.available()) return null;
  try {
    const solved = browser.solve(pageUrl, {
      solve_turnstile: true,
      wait_ms: 3000,
      timeout_ms: 25000,
      click_selector: "a.download, button.download, #download, a[href*='/start/']",
    });
    if (/File not found|does not exist or has been deleted/i.test(solved.html || "")) {
      return { outcome: "not_found", provider: "workupload", message: "Workupload file not found" };
    }
    const hdrs = { Referer: "https://workupload.com/start/" + fileId };
    if (solved.user_agent) hdrs["User-Agent"] = solved.user_agent;
    if (solved.cookies && typeof solved.cookies === "object") {
      const pairs = Object.keys(solved.cookies).map((k) => k + "=" + solved.cookies[k]);
      if (pairs.length) hdrs.Cookie = pairs.join("; ");
    }
    let dlUrl = (solved.downloads && solved.downloads[0]) || null;
    if (!dlUrl && solved.json_urls && solved.json_urls.length) {
      for (let i = 0; i < solved.json_urls.length; i++) {
        if (/workupload\.com\/api\/file\/getDownloadServer/i.test(solved.json_urls[i])) continue;
        dlUrl = solved.json_urls[i];
        break;
      }
    }
    if (!dlUrl) {
      const apiResp = http.get("https://workupload.com/api/file/getDownloadServer/" + fileId, {
        headers: Object.assign({ Accept: "application/json" }, hdrs),
      });
      if (apiResp && apiResp.status >= 200 && apiResp.status < 300) {
        try {
          const parsed = JSON.parse(apiResp.body || "{}");
          dlUrl = (parsed && parsed.data && parsed.data.url) || (parsed && parsed.url) || null;
        } catch (_) {}
      }
    }
    if (dlUrl) {
      return {
        items: [{
          source_url: inputUrl,
          direct_url: dlUrl,
          filename: filename,
          size: size,
          headers: hdrs,
          accept_ranges: true,
          item_id: fileId,
        }],
      };
    }
  } catch (_) {}
  return null;
}

function resolve(inputUrl) {
  const m = inputUrl.match(/workupload\.com\/(?:file|start|archive)\/([A-Za-z0-9_-]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "workupload",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=workupload unsupported_url",
    };
  }
  const fileId = m[1];
  const filePageUrl = "https://workupload.com/file/" + fileId;
  const pageResp = http.get(filePageUrl);
  const pageGate = checkGate(pageResp, filePageUrl);
  if (pageGate) {
    if (pageGate.outcome === "needs_captcha") {
      const solvedRes = tryBrowserSolve(filePageUrl, fileId, inputUrl, fileId + ".bin", null);
      if (solvedRes) return solvedRes;
    }
    return pageGate;
  }

  const body = pageResp.body || "";
  if (PASSWORD_RE.test(body)) {
    return {
      outcome: "needs_user",
      provider: "workupload",
      kind: "password",
      message: "Workupload link requires a password",
      details: { url: filePageUrl, host: "workupload.com" },
    };
  }

  let filename = fileId + ".bin";
  let size = null;
  const cells = html.select(body, "table td");
  for (let i = 0; i + 1 < cells.length; i += 2) {
    const label = (cells[i].text || "").toLowerCase();
    const val = (cells[i + 1].text || "").trim();
    if (label.indexOf("file name") !== -1 && val) filename = val;
    if (label.indexOf("file size") !== -1 && val) size = parseHumanSize(val);
  }

  // Prime session via /start/<id>
  const startUrl = "https://workupload.com/start/" + fileId;
  const startResp = http.get(startUrl, { headers: { Referer: filePageUrl } });
  const startGate = checkGate(startResp, startUrl);
  if (startGate) {
    if (startGate.outcome === "needs_captcha") {
      const solvedRes = tryBrowserSolve(startUrl, fileId, inputUrl, filename, size);
      if (solvedRes) return solvedRes;
    }
    return startGate;
  }

  const apiResp = http.get("https://workupload.com/api/file/getDownloadServer/" + fileId, {
    headers: { Accept: "application/json", Referer: startUrl },
  });
  const apiGate = checkGate(apiResp, startUrl);
  if (apiGate) {
    if (apiGate.outcome === "needs_captcha") {
      const solvedRes = tryBrowserSolve(startUrl, fileId, inputUrl, filename, size);
      if (solvedRes) return solvedRes;
    }
    return apiGate;
  }

  let parsed = null;
  try {
    parsed = JSON.parse(apiResp.body || "{}");
  } catch (_) {
    const solvedRes = tryBrowserSolve(startUrl, fileId, inputUrl, filename, size);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "workupload",
      kind: "browser_session",
      page_url: startUrl,
      site_key: null,
      reason: "Workupload API returned non-JSON challenge response",
    };
  }
  const dlUrl = (parsed && parsed.data && parsed.data.url) || (parsed && parsed.url);
  if (!dlUrl) {
    const solvedRes = tryBrowserSolve(startUrl, fileId, inputUrl, filename, size);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "workupload",
      kind: "browser_session",
      page_url: startUrl,
      site_key: null,
      reason: "Workupload API did not return a download server",
    };
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: dlUrl,
      filename: filename,
      size: size,
      headers: { Referer: startUrl },
      accept_ranges: true,
      item_id: fileId,
    }],
  };
}
