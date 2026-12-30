// Sandboxed QuickJS (rquickjs) SimFileShare resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function parseContentRangeSize(h) {
  const m = String(h || "").match(/\/(\d+)\s*$/);
  return m ? parseInt(m[1], 10) : null;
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

function basenameFromUrl(u) {
  const clean = String(u || "").split("#")[0].split("?")[0];
  const parts = clean.split("/").filter(Boolean);
  if (!parts.length) return "simfileshare_file";
  try { return decodeURIComponent(parts[parts.length - 1]); } catch (_) { return parts[parts.length - 1]; }
}

function probeDirect(targetUrl, referer, fallbackName) {
  const resp = http.get(targetUrl, {
    headers: { Range: "bytes=0-3", Referer: referer },
  });
  if (resp.status === 404 || resp.status === 410) return { notFound: true, status: resp.status };
  if (resp.status === 429) return { rateLimited: true };
  if (resp.challenge) return { challenge: resp.challenge, url: resp.url };
  const hdrs = resp.headers || {};
  const size = parseContentRangeSize(hdrs["content-range"]) ||
    (hdrs["content-length"] && /^\d+$/.test(hdrs["content-length"]) ? parseInt(hdrs["content-length"], 10) : null);
  const fname = parseCdFilename(hdrs["content-disposition"]) || fallbackName || basenameFromUrl(resp.url || targetUrl);
  return {
    direct_url: resp.url || targetUrl,
    filename: fname,
    size: size,
  };
}

function resolve(inputUrl) {
  const slug = basenameFromUrl(inputUrl);
  const isFast = /https?:\/\/simfil\.es\//i.test(inputUrl) || /\/download\//i.test(inputUrl);
  if (isFast) {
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

  const page = http.get(inputUrl);
  if (page.status === 404 || page.status === 410) {
    return { outcome: "not_found", provider: "simfileshare", message: "SimFileShare file not found" };
  }
  if (page.status === 429) {
    return { outcome: "rate_limited", provider: "simfileshare", message: "SimFileShare rate limited" };
  }
  if (page.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "simfileshare",
      kind: page.challenge.kind || "browser_session",
      page_url: page.url || inputUrl,
      site_key: page.challenge.site_key || null,
      reason: page.challenge.reason || "challenge",
    };
  }
  const finalUrl = page.url || inputUrl;
  const body = page.body || "";
  const titleEl = html.selectOne(body, "title");
  let fallbackName = slug;
  if (titleEl && titleEl.text) {
    const t = titleEl.text.replace(/\s*[-|]\s*SimFileShare.*$/i, "").trim();
    if (t) fallbackName = t;
  }

  let target = null;
  let m = body.match(/href\s*=\s*["'](https?:\/\/(?:cdn\.)?simfileshare\.net\/download\/\d+\/?[^"'\s<>]*)["']/i) ||
          body.match(/href\s*=\s*["'](\/download\/\d+\/?)["']/i);
  if (m) {
    target = url.resolve(finalUrl, unescapeHtml(m[1]));
  } else {
    const idm = finalUrl.match(/\/(?:filedetails|download)\/(\d+)/i);
    if (idm) target = "https://simfileshare.net/download/" + idm[1] + "/";
  }
  if (!target) {
    return {
      outcome: "fallback_to_python",
      provider: "simfileshare",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=simfileshare download_link_not_found",
    };
  }

  const probed = probeDirect(target, finalUrl, fallbackName);
  if (probed.notFound) {
    return { outcome: "not_found", provider: "simfileshare", message: "SimFileShare file not found" };
  }
  if (probed.rateLimited) {
    return { outcome: "rate_limited", provider: "simfileshare", message: "SimFileShare rate limited" };
  }
  if (probed.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "simfileshare",
      kind: probed.challenge.kind || "browser_session",
      page_url: probed.url || target,
      site_key: probed.challenge.site_key || null,
      reason: probed.challenge.reason || "challenge",
    };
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
