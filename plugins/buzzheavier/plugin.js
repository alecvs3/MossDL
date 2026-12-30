// Sandboxed QuickJS (rquickjs) Buzzheavier resolver.
function extractFilename(u, fallback) {
  try {
    const clean = String(u || "").split("?")[0].split("#")[0];
    const seg = clean.split("/").pop();
    if (seg && seg.indexOf(".") !== -1) return decodeURIComponent(seg);
  } catch (_) {}
  return fallback || "download.bin";
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "buzzheavier", message: "Buzzheavier file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const check = (answer) => ({
    outcome: "needs_captcha",
    provider: "buzzheavier",
    kind: (answer.challenge && answer.challenge.kind) || "browser_session",
    page_url: finalUrl,
    site_key: (answer.challenge && answer.challenge.site_key) || null,
    reason: "Buzzheavier asks for a browser check",
  });
  // The site's own download button, pressed in the browser.
  const inBrowser = (answer, name) => {
    if (!browser.available()) return check(answer);
    let solved = null;
    try {
      solved = browser.solve(finalUrl, { solve_turnstile: true, wait_ms: 2000, timeout_ms: 35000, click_selector: "[hx-get*='/download']" });
    } catch (_) {
      // Nothing to press: the check may have hidden that the file has expired.
      try {
        const page = browser.render(finalUrl, { timeout_ms: 20000 });
        if (/<title>\s*Not Found/i.test(page.html || "")) {
          return { outcome: "not_found", provider: "buzzheavier", message: "Buzzheavier file not found" };
        }
      } catch (_) {}
      return check(answer);
    }
    const file = solved.downloads && solved.downloads[0];
    if (!file) return check(answer);
    const headers = { Referer: finalUrl };
    if (solved.user_agent) headers["User-Agent"] = solved.user_agent;
    return {
      items: [{ source_url: inputUrl, direct_url: file, filename: name || extractFilename(file, "buzzheavier.bin"), size: null, headers: headers, accept_ranges: true }],
    };
  };
  if (resp.challenge) return inBrowser(resp, "");

  const titleEl = html.selectOne(body, "title");
  let filename = (titleEl && titleEl.text) ? titleEl.text.trim() : "";

  let hxGet = null;
  const dlBtn = html.selectOne(body, "[hx-get]");
  if (dlBtn && dlBtn.attrs && dlBtn.attrs["hx-get"]) {
    hxGet = dlBtn.attrs["hx-get"];
  } else {
    const m = body.match(/hx-get=["']([^"']+)["']/i);
    if (m) hxGet = m[1];
  }

  const dlEndpoint = hxGet
    ? url.resolve(finalUrl, hxGet)
    : finalUrl.replace(/\/+$/, "") + "/download";

  const dlResp = http.get(dlEndpoint, {
    headers: {
      Referer: finalUrl,
      "HX-Request": "true",
      "HX-Current-URL": finalUrl,
    },
  });

  const hdrs = dlResp.headers || {};
  let direct = hdrs["hx-redirect"] || hdrs["location"] || "";
  if (!direct && (dlResp.challenge || /challenges\.cloudflare\.com|cf-turnstile/i.test(dlResp.body || ""))) return inBrowser(dlResp, filename);
  // Only a bare address is the file; a page has addresses of scripts in it.
  if (!direct && /^\s*https?:\/\/[^\s"'<>]+\s*$/i.test(dlResp.body || "")) direct = dlResp.body.trim();
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "buzzheavier",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=buzzheavier missing_hx_redirect",
    };
  }

  const absDirect = url.resolve(finalUrl, direct);
  if (!filename) {
    filename = extractFilename(absDirect, "buzzheavier.bin");
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: absDirect,
      filename: filename,
      size: null,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
