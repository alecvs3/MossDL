// Sandboxed QuickJS (rquickjs) ShareMods (XFileSharing) resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function parseTotalSize(hdrs, status) {
  const cr = hdrs && hdrs["content-range"];
  if (cr) {
    const m = cr.match(/\/(\d+)\s*$/);
    if (m) return parseInt(m[1], 10);
  }
  const cl = hdrs && hdrs["content-length"];
  if (cl && /^\d+$/.test(cl)) {
    const n = parseInt(cl, 10);
    if (status === 200 || n > 4) return n;
  }
  return null;
}

function filenameFromCd(cd) {
  if (!cd) return null;
  let m = cd.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)/i);
  if (m) {
    try { return decodeURIComponent(m[1].trim().replace(/^["']|["']$/g, "")); } catch (_) {}
  }
  m = cd.match(/filename\s*=\s*"([^"]+)"/i) || cd.match(/filename\s*=\s*([^;\r\n]+)/i);
  if (m) return m[1].trim().replace(/^["']|["']$/g, "");
  return null;
}

function isHtmlResponse(hdrs, body) {
  const ct = ((hdrs && hdrs["content-type"]) || "").split(";")[0].trim().toLowerCase();
  if (ct === "text/html" || ct === "application/xhtml+xml") return true;
  const trimmed = String(body || "").trimStart().slice(0, 64).toLowerCase();
  return trimmed.startsWith("<!doctype html") || trimmed.startsWith("<html");
}

function detectGate(markup, status, pageUrl) {
  const text = String(markup || "");
  if (/cf-turnstile|challenges\.cloudflare\.com\/turnstile/i.test(text)) {
    return {
      outcome: "needs_captcha",
      provider: "sharemods",
      kind: "turnstile",
      page_url: pageUrl,
      site_key: null,
      reason: "ShareMods requires turnstile verification",
    };
  }
  if (/g-recaptcha|google\.com\/recaptcha\/api/i.test(text)) {
    return {
      outcome: "needs_captcha",
      provider: "sharemods",
      kind: "recaptcha",
      page_url: pageUrl,
      site_key: null,
      reason: "ShareMods requires recaptcha verification",
    };
  }
  if (/h-captcha|hcaptcha\.com\/1\/api/i.test(text)) {
    return {
      outcome: "needs_captcha",
      provider: "sharemods",
      kind: "hcaptcha",
      page_url: pageUrl,
      site_key: null,
      reason: "ShareMods requires hcaptcha verification",
    };
  }
  if (/just a moment\.\.\.|cf-browser-verification|challenge-platform\/h\/[a-z]\/orchestrate/i.test(text)) {
    return {
      outcome: "needs_captcha",
      provider: "sharemods",
      kind: "cloudflare",
      page_url: pageUrl,
      site_key: null,
      reason: "ShareMods requires cloudflare verification",
    };
  }
  if (status === 401 || status === 403) {
    return {
      outcome: "needs_user",
      provider: "sharemods",
      kind: "browser_handoff",
      message: "ShareMods blocked automated access (HTTP " + status + ")",
      details: { url: pageUrl, status: status },
    };
  }
  return null;
}

function extractDirectLink(markup, baseUrl) {
  const btn = html.selectOne(
    markup,
    "a#downloadbtn[href], a.download-btn[href], a.download-button[href], a.downloadbtn[href], a.dl2-btn[href], a[href*='/files/'], a[href*='/cgi-bin/dl.cgi/']"
  );
  if (btn && btn.attrs && btn.attrs.href) {
    return url.resolve(baseUrl, btn.attrs.href);
  }
  const pats = [
    /href\s*=\s*["'](https?:\/\/[^"'\s<>]*sharemods\.com[^"'\s<>]*\/(?:d|files|cgi-bin\/dl\.cgi)\/[^"'\s<>]+)["']/i,
    /href\s*=\s*["'](https?:\/\/[^"'\s<>]+\/cgi-bin\/dl\.cgi\/[^"'\s<>]+)["']/i,
    /href\s*=\s*["'](https?:\/\/[^"'\s<>]+)["'][^>]*id\s*=\s*["']downloadbtn["']/i,
    /id\s*=\s*["']downloadbtn["'][^>]*href\s*=\s*["']([^"'\s<>]+)["']/i,
  ];
  for (let i = 0; i < pats.length; i++) {
    const m = markup.match(pats[i]);
    if (m) return url.resolve(baseUrl, unescapeHtml(m[1]));
  }
  return null;
}

function pickDownloadForm(markup, baseUrl) {
  const rx = /<form\b([^>]*)>([\s\S]*?)<\/form>/gi;
  let fm;
  while ((fm = rx.exec(markup)) !== null) {
    const attrs = fm[1] || "";
    const inner = fm[2] || "";
    if (/type\s*=\s*["']?password/i.test(inner)) continue;
    const inputs = html.select(inner, "input[name]");
    const fields = {};
    for (let i = 0; i < inputs.length; i++) {
      const a = inputs[i].attrs || {};
      const name = (a.name || "").trim();
      if (!name) continue;
      const itype = (a.type || "text").toLowerCase();
      if ((itype === "checkbox" || itype === "radio") && a.checked === undefined) continue;
      if (fields[name] === undefined) fields[name] = a.value || "";
    }
    const op = String(fields.op || "").toLowerCase();
    if (
      op === "download1" ||
      op === "download2" ||
      fields.method_free !== undefined ||
      (fields.id !== undefined && fields.rand !== undefined)
    ) {
      const actM = attrs.match(/action\s*=\s*["']([^"']*)["']/i);
      const action = url.resolve(baseUrl, (actM && actM[1]) ? unescapeHtml(actM[1]) : baseUrl);
      return { action: action, fields: fields };
    }
  }
  return null;
}

function encodeForm(fields) {
  const keys = Object.keys(fields);
  const pairs = [];
  for (let i = 0; i < keys.length; i++) {
    pairs.push(encodeURIComponent(keys[i]) + "=" + encodeURIComponent(fields[keys[i]]));
  }
  return pairs.join("&");
}

function cookieHeaderFromMap(cookies) {
  if (!cookies || typeof cookies !== "object") return "";
  const keys = Object.keys(cookies);
  const parts = [];
  for (let i = 0; i < keys.length; i++) {
    parts.push(keys[i] + "=" + cookies[keys[i]]);
  }
  return parts.join("; ");
}

function buildResult(inputUrl, resolvedUrl, referer, hdrs, status, fallbackName, extraHeaders) {
  const size = parseTotalSize(hdrs, status);
  const cdName = filenameFromCd(hdrs && hdrs["content-disposition"]);
  let leaf = "";
  try { leaf = decodeURIComponent(resolvedUrl.split("?")[0].split("/").pop() || ""); } catch (_) {}
  const filename = cdName || (leaf && leaf.indexOf(".") !== -1 ? leaf : "") || fallbackName || "mod.zip";
  const reqHeaders = { Referer: referer };
  if (extraHeaders && extraHeaders["User-Agent"]) {
    reqHeaders["User-Agent"] = extraHeaders["User-Agent"];
  }
  return {
    items: [{
      source_url: inputUrl,
      direct_url: resolvedUrl,
      filename: filename,
      size: size,
      headers: reqHeaders,
      accept_ranges: true,
    }],
  };
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "sharemods", message: "ShareMods file not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "sharemods", message: "ShareMods rate limited" };
  }
  let markup = resp.body || "";
  let currentUrl = resp.url || inputUrl;
  let fallbackName = inputUrl.split("?")[0].split("/").pop().replace(/\.html$/i, "") || "mod.zip";
  try { fallbackName = decodeURIComponent(fallbackName); } catch (_) {}

  let sessionHeaders = {};
  let triedBrowser = false;

  const initGate = resp.challenge
    ? {
        outcome: "needs_captcha",
        provider: "sharemods",
        kind: resp.challenge.kind || "browser_session",
        page_url: currentUrl,
        site_key: resp.challenge.site_key || null,
        reason: resp.challenge.reason || "challenge",
      }
    : detectGate(markup, resp.status, currentUrl);

  if (initGate) {
    if (browser.available()) {
      triedBrowser = true;
      try {
        const solved = browser.solve(currentUrl, {
          solve_turnstile: true,
          wait_ms: 2500,
          timeout_ms: 25000,
          click_selector: "#downloadbtn, a.download-btn, a.download-button, button[type='submit']",
        });
        if (solved.user_agent) sessionHeaders["User-Agent"] = solved.user_agent;
        const cookieStr = cookieHeaderFromMap(solved.cookies);
        if (cookieStr) sessionHeaders.Cookie = cookieStr;
        const captured = (solved.downloads && solved.downloads[0]) || null;
        if (captured) {
          return buildResult(inputUrl, captured, solved.url || currentUrl, null, 200, fallbackName, sessionHeaders);
        }
        if (solved.html && !detectGate(solved.html, 200, solved.url || currentUrl)) {
          markup = solved.html;
          currentUrl = solved.url || currentUrl;
        } else {
          return initGate;
        }
      } catch (_) {
        return initGate;
      }
    } else {
      return initGate;
    }
  }

  for (let step = 0; step < 2; step++) {
    const direct = extractDirectLink(markup, currentUrl);
    if (direct) {
      const probe = http.get(direct, { headers: Object.assign({ Range: "bytes=0-3", Referer: currentUrl }, sessionHeaders) });
      if (!isHtmlResponse(probe && probe.headers, probe && probe.body)) {
        const resolvedUrl = (probe && probe.url) ? probe.url : direct;
        return buildResult(inputUrl, resolvedUrl, currentUrl, probe && probe.headers, probe && probe.status, fallbackName, sessionHeaders);
      }
      const pGate = detectGate(probe && probe.body, probe && probe.status, (probe && probe.url) || direct);
      if (pGate) return pGate;
      markup = (probe && probe.body) || "";
      currentUrl = (probe && probe.url) || direct;
      continue;
    }

    const form = pickDownloadForm(markup, currentUrl);
    if (!form) break;

    const postResp = http.post(form.action, {
      headers: Object.assign({
        "Content-Type": "application/x-www-form-urlencoded",
        Referer: currentUrl,
      }, sessionHeaders),
      body: encodeForm(form.fields),
      allow_redirects: false,
    });
    if (postResp.status === 404 || postResp.status === 410) {
      return { outcome: "not_found", provider: "sharemods", message: "ShareMods file not found" };
    }
    if (postResp.status === 429) {
      return { outcome: "rate_limited", provider: "sharemods", message: "ShareMods rate limited" };
    }
    if (postResp.challenge) {
      return {
        outcome: "needs_captcha",
        provider: "sharemods",
        kind: postResp.challenge.kind || "browser_session",
        page_url: postResp.url || form.action,
        site_key: postResp.challenge.site_key || null,
        reason: postResp.challenge.reason || "challenge",
      };
    }

    const loc = postResp.headers && postResp.headers["location"];
    if (postResp.status >= 300 && postResp.status < 400 && loc) {
      const target = url.resolve(currentUrl, loc);
      const probe = http.get(target, { headers: Object.assign({ Range: "bytes=0-3", Referer: currentUrl }, sessionHeaders) });
      if (!isHtmlResponse(probe && probe.headers, probe && probe.body)) {
        const resolvedUrl = (probe && probe.url) ? probe.url : target;
        return buildResult(inputUrl, resolvedUrl, currentUrl, probe && probe.headers, probe && probe.status, fallbackName, sessionHeaders);
      }
      markup = (probe && probe.body) || "";
      currentUrl = (probe && probe.url) || target;
      continue;
    }

    if ((postResp.status === 200 || postResp.status === 206) && !isHtmlResponse(postResp.headers, postResp.body)) {
      const resolvedUrl = postResp.url || form.action;
      return buildResult(inputUrl, resolvedUrl, currentUrl, postResp.headers, postResp.status, fallbackName, sessionHeaders);
    }

    markup = postResp.body || "";
    currentUrl = postResp.url || form.action;
    const postGate = detectGate(markup, postResp.status, currentUrl);
    if (postGate) return postGate;
  }

  const finalDirect = extractDirectLink(markup, currentUrl);
  if (finalDirect) {
    const probe = http.get(finalDirect, { headers: Object.assign({ Range: "bytes=0-3", Referer: currentUrl }, sessionHeaders) });
    if (!isHtmlResponse(probe && probe.headers, probe && probe.body)) {
      const resolvedUrl = (probe && probe.url) ? probe.url : finalDirect;
      return buildResult(inputUrl, resolvedUrl, currentUrl, probe && probe.headers, probe && probe.status, fallbackName, sessionHeaders);
    }
  }

  if (!triedBrowser && browser.available()) {
    try {
      const solved = browser.solve(currentUrl, {
        solve_turnstile: true,
        wait_ms: 5500,
        timeout_ms: 25000,
        click_selector: "#downloadbtn, a.download-btn, a.download-button, button[type='submit']",
      });
      const hdrs = {};
      if (solved.user_agent) hdrs["User-Agent"] = solved.user_agent;
      const cookieStr = cookieHeaderFromMap(solved.cookies);
      if (cookieStr) hdrs.Cookie = cookieStr;
      const captured = (solved.downloads && solved.downloads[0]) ||
                       (solved.html ? extractDirectLink(solved.html, solved.url || currentUrl) : null);
      if (captured) {
        return buildResult(inputUrl, captured, solved.url || currentUrl, null, 200, fallbackName, hdrs);
      }
    } catch (_) {}
  }

  const finalGate = detectGate(markup, 200, currentUrl);
  if (finalGate) return finalGate;

  const isCountdown = /(?:please\s+wait\s+\d+\s*(?:sec|second)|seconds?\s+remaining|countdown|download\s+link\s+will\s+be\s+ready)/i.test(markup);
  return {
    outcome: "needs_user",
    provider: "sharemods",
    kind: "browser_handoff",
    message: isCountdown
      ? "ShareMods requires completing a countdown timer in the browser"
      : "Continue the ShareMods download in your browser",
    details: { url: currentUrl, reason: isCountdown ? "countdown_gate" : "browser_handoff" },
  };
}
