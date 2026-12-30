// Sandboxed QuickJS (rquickjs) ModsFire resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function parseTotalSize(hdrs) {
  const cr = hdrs["content-range"] || "";
  const m = cr.match(/\/(\d+)\s*$/);
  if (m) return parseInt(m[1], 10);
  const cl = hdrs["content-length"] || "";
  return /^\d+$/.test(cl) ? parseInt(cl, 10) : null;
}

function parseCdFilename(cd) {
  if (!cd) return null;
  let m = cd.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)/i);
  if (m) {
    try { return decodeURIComponent(m[1].trim().replace(/^["']|["']$/g, "")); } catch (_) {}
  }
  m = cd.match(/filename\s*=\s*"([^"]+)"/i) || cd.match(/filename\s*=\s*([^;\r\n]+)/i);
  return m ? m[1].trim().replace(/^["']|["']$/g, "") : null;
}

function findTarget(markup, finalUrl) {
  const pats = [
    /href\s*=\s*["'](https?:\/\/(?:www\.)?modsfire\.com\/d\/[^"'\s<>]+)["']/i,
    /href\s*=\s*["'](\/d\/[A-Za-z0-9_-]+)["']/i,
    /class\s*=\s*["'][^"']*download-button[^"']*["'][^>]*href\s*=\s*["']([^"'\s<>]+)["']/i,
    /href\s*=\s*["']([^"'\s<>]+)["'][^>]*class\s*=\s*["'][^"']*download-button[^"']*["']/i,
  ];
  for (let i = 0; i < pats.length; i++) {
    const m = markup.match(pats[i]);
    if (m) return url.resolve(finalUrl, unescapeHtml(m[1]));
  }
  return null;
}

function probeDirect(targetUrl, referer, fallbackName) {
  const resp = http.get(targetUrl, {
    headers: { Range: "bytes=0-3", Referer: referer },
  });
  if (resp.status === 404 || resp.status === 410) return { notFound: true };
  if (resp.status === 429) return { rateLimited: true };
  const hdrs = resp.headers || {};
  const fname = parseCdFilename(hdrs["content-disposition"]) || fallbackName;
  return {
    direct_url: resp.url || targetUrl,
    filename: fname,
    size: parseTotalSize(hdrs),
  };
}

function resolve(inputUrl) {
  const segs = inputUrl.split("?")[0].split("#")[0].split("/").filter(Boolean);
  const slug = segs.length ? segs[segs.length - 1] : "modsfire_file";

  if (/\/d\//i.test(inputUrl)) {
    const probed = probeDirect(inputUrl, inputUrl, slug);
    if (probed.direct_url) {
      return {
        items: [{
          source_url: inputUrl,
          direct_url: probed.direct_url,
          filename: probed.filename,
          size: probed.size,
          headers: { Referer: inputUrl },
          accept_ranges: true,
        }],
      };
    }
  }

  let page = http.get(inputUrl);
  if (page.status === 404 || page.status === 410) {
    return { outcome: "not_found", provider: "modsfire", message: "ModsFire file not found" };
  }
  if (page.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "modsfire",
      kind: page.challenge.kind || "browser_session",
      page_url: page.url || inputUrl,
      site_key: page.challenge.site_key || null,
      reason: page.challenge.reason || "challenge",
    };
  }
  let finalUrl = page.url || inputUrl;
  let markup = page.body || "";
  const titleEl = html.selectOne(markup, "title");
  let fallbackName = slug;
  if (titleEl && titleEl.text) {
    const t = titleEl.text.replace(/\s*[-|]\s*ModsFire.*$/i, "").trim();
    if (t) fallbackName = t;
  }

  let target = findTarget(markup, finalUrl);
  if (target && /\/download\//i.test(target)) {
    page = http.get(target, { headers: { Referer: finalUrl } });
    finalUrl = page.url || target;
    markup = page.body || "";
    target = findTarget(markup, finalUrl);
  }
  if (!target) {
    return {
      outcome: "fallback_to_python",
      provider: "modsfire",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=modsfire download_link_not_found",
    };
  }

  const probed = probeDirect(target, finalUrl, fallbackName);
  if (probed.notFound) {
    return { outcome: "not_found", provider: "modsfire", message: "ModsFire file not found" };
  }
  if (probed.rateLimited) {
    return { outcome: "rate_limited", provider: "modsfire", message: "ModsFire rate limited" };
  }
  return {
    items: [{
      source_url: inputUrl,
      direct_url: probed.direct_url,
      filename: probed.filename,
      size: probed.size,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
