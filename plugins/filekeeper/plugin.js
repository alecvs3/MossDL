// Sandboxed QuickJS (rquickjs) FileKeeper resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function tryBrowserSolve(targetUrl, inputUrl, fname, itemId, waitMs) {
  if (!browser.available()) return null;
  try {
    const w = waitMs || 3500;
    const solved = browser.solve(targetUrl, {
      solve_turnstile: true,
      wait_ms: w,
      timeout_ms: Math.max(25000, w + 15000),
      click_selector: "#download-countdown button, button[type='submit'], button.download-btn, a.download-btn",
    });
    let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
    if (!dlUrl && solved.html) {
      const m = solved.html.match(/href=["'](https?:\/\/[^"']+\/d\/[^"']+)["']/i);
      if (m) dlUrl = unescapeHtml(m[1]);
    }
    if (dlUrl && dlUrl.indexOf("filekeeper.net") === -1) {
      const hdrs = { Referer: "https://filekeeper.net/" };
      if (solved.user_agent) hdrs["User-Agent"] = solved.user_agent;
      return {
        items: [{
          source_url: inputUrl,
          direct_url: dlUrl,
          filename: fname,
          headers: hdrs,
          accept_ranges: true,
          item_id: itemId || null,
        }],
      };
    }
  } catch (_) {}
  return null;
}

function resolve(inputUrl) {
  const site = "https://filekeeper.net";
  const formPage = site + "/download";
  const pathM = inputUrl.match(/^https?:\/\/[^/]+(\/[^?#]*)/i);
  const path = pathM ? pathM[1] : "/";
  const openUrl = site + path;

  const resp = http.get(openUrl, { headers: { "Accept-Language": "en" } });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "filekeeper", message: "FileKeeper file not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "filekeeper", message: "FileKeeper rate limited" };
  }
  const pathSegs = path.split("/").filter(Boolean);
  let fname = pathSegs.length ? decodeURIComponent(pathSegs[pathSegs.length - 1]) : "filekeeper_file";
  fname = fname.replace(/[/\\]/g, "_");

  if (resp.challenge) {
    const solvedRes = tryBrowserSolve(resp.url || openUrl, inputUrl, fname, null, 3500);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "filekeeper",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || openUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";

  const nameM = text.match(/<p\b[^>]*>\s*File name\s*<\/p>\s*<p\b[^>]*>\s*([^<]+?)\s*<\/p>/i);
  if (nameM) {
    fname = unescapeHtml(nameM[1].trim()).replace(/[/\\]/g, "_");
  }

  const divM = text.match(/<div\b[^>]*\bid=["']download-countdown["'][^>]*>/i);
  if (!divM) {
    const solvedRes = tryBrowserSolve(openUrl, inputUrl, fname, null, 3500);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_user",
      provider: "filekeeper",
      kind: "browser_handoff",
      message: "Continue the FileKeeper download in your browser",
      details: { url: inputUrl, reason: "page_not_recognised" },
    };
  }
  const details = {};
  const attrRx = /\bdata-([\w-]+)=["']([^"']*)["']/gi;
  let am;
  while ((am = attrRx.exec(divM[0])) !== null) {
    details[am[1].toLowerCase()] = unescapeHtml(am[2]);
  }
  if (!details.code || !/^\d+$/.test(details.countdown || "")) {
    const solvedRes = tryBrowserSolve(openUrl, inputUrl, fname, details.code || null, 3500);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_user",
      provider: "filekeeper",
      kind: "browser_handoff",
      message: "Continue the FileKeeper download in your browser",
      details: { url: inputUrl, reason: "page_not_recognised" },
    };
  }
  if (details["has-captcha"] === "true") {
    const solvedRes = tryBrowserSolve(openUrl, inputUrl, fname, details.code, 3500);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_user",
      provider: "filekeeper",
      kind: "browser_handoff",
      message: "Continue the FileKeeper download in your browser",
      details: { url: inputUrl, reason: "check_not_recognised" },
    };
  }
  if (details["has-password"] === "true") {
    return {
      outcome: "needs_user",
      provider: "filekeeper",
      kind: "password",
      message: "FileKeeper link requires a password",
      details: { url: inputUrl },
    };
  }
  const seconds = parseInt(details.countdown, 10);
  if (seconds > 0 && seconds <= 25) {
    sleep(seconds * 1000 + 400);
  } else if (seconds > 25) {
    return {
      outcome: "needs_user",
      provider: "filekeeper",
      kind: "browser_handoff",
      message: "Continue the FileKeeper download in your browser",
      details: { url: inputUrl, reason: "countdown_gate", countdown_seconds: seconds },
    };
  }

  const formBody = [
    "op=download2",
    "id=" + encodeURIComponent(details.code),
    "rand=" + encodeURIComponent(details.rand || ""),
    "referer=" + encodeURIComponent(details.referer || ""),
    "method_free=" + encodeURIComponent(details.method || "Free download"),
    "down_direct=1",
  ].join("&");

  const postHdrs = {
    "Content-Type": "application/x-www-form-urlencoded",
    Origin: site,
    Referer: formPage,
    "Accept-Language": "en",
  };
  const sc = (resp.headers && resp.headers["set-cookie"]) || "";
  if (sc) postHdrs.Cookie = sc.split(";")[0].trim();

  const postResp = http.post(formPage, {
    headers: postHdrs,
    body: formBody,
    allow_redirects: false,
  });
  if (postResp.status === 429) {
    return { outcome: "rate_limited", provider: "filekeeper", message: "FileKeeper rate limited" };
  }
  if (postResp.challenge) {
    const solvedRes = tryBrowserSolve(openUrl, inputUrl, fname, details.code, 3500);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "filekeeper",
      kind: postResp.challenge.kind || "browser_session",
      page_url: postResp.url || formPage,
      site_key: postResp.challenge.site_key || null,
      reason: postResp.challenge.reason || "challenge",
    };
  }
  const loc = (postResp.headers && postResp.headers["location"]) || "";
  const link = loc ? url.resolve(formPage, loc) : "";
  if (postResp.status === 401 || postResp.status === 403 || !link || link.indexOf("filekeeper.net") !== -1) {
    const solvedRes = tryBrowserSolve(openUrl, inputUrl, fname, details.code, seconds > 0 && seconds <= 20 ? seconds * 1000 + 1000 : 3500);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_user",
      provider: "filekeeper",
      kind: "browser_handoff",
      message: "Continue the FileKeeper download in your browser",
      details: { url: inputUrl, reason: seconds > 0 ? "countdown_gate" : "no_file_redirect" },
    };
  }

  if (browser.available()) {
    try {
      const probe = http.get(link, { headers: { Range: "bytes=0-3", Referer: site + "/" } });
      if (probe && (probe.status === 401 || probe.status === 403)) {
        const solvedRes = tryBrowserSolve(openUrl, inputUrl, fname, details.code, seconds > 0 && seconds <= 20 ? seconds * 1000 + 1000 : 3500);
        if (solvedRes) return solvedRes;
      }
    } catch (_) {}
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: link,
      filename: fname,
      headers: { Referer: site + "/" },
      accept_ranges: true,
      item_id: details.code,
    }],
  };
}
