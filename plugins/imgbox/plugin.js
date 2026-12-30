// Sandboxed QuickJS (rquickjs) ImgBox resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "imgbox", message: "ImgBox image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "imgbox",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  if (inputUrl.indexOf("/g/") !== -1) {
    const items = [];
    const seen = {};
    const rx = /href=["'](\/[A-Za-z0-9_-]+)["'][^>]*>[\s\S]*?<img/g;
    let m;
    while ((m = rx.exec(text)) !== null) {
      const child = url.resolve(finalUrl, m[1]);
      if (seen[child]) continue;
      seen[child] = true;
      const segs = child.split("/").filter(Boolean);
      items.push({
        source_url: inputUrl,
        direct_url: child,
        filename: segs[segs.length - 1] || "image.jpg",
        accept_ranges: true,
      });
    }
    if (items.length) return { items: items };
  }

  const m = text.match(/id=["']img["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/src=["']([^"']*(?:images2\.imgbox\.com|imgbox\.com)[^"']+)["']/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "imgbox",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=imgbox image_not_found",
    };
  }
  const direct = url.resolve(finalUrl, unescapeHtml(m[1]));
  const segs = direct.split("?")[0].split("/").filter(Boolean);
  const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "image.jpg";
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      accept_ranges: true,
    }],
  };
}
