// Sandboxed QuickJS (rquickjs) PixHost resolver.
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
    return { outcome: "not_found", provider: "pixhost", message: "PixHost image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "pixhost",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  if (inputUrl.indexOf("/gallery/") !== -1) {
    const items = [];
    const seen = {};
    const rx = /href=["'](https?:\/\/[^"']*pixhost\.(?:to|cc|org)\/show\/[^"']+)["']/gi;
    let m;
    while ((m = rx.exec(text)) !== null) {
      const child = unescapeHtml(m[1]);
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

  const m = text.match(/id=["']image["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/property=["']og:image["'][^>]*content=["']([^"']+)["']/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "pixhost",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=pixhost image_not_found",
    };
  }
  const direct = unescapeHtml(m[1]);
  const segs = direct.split("?")[0].split("/").filter(Boolean);
  const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "image.jpg";
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      headers: {
        Referer: finalUrl,
        "Sec-Fetch-Dest": "image",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "same-site",
      },
      accept_ranges: true,
    }],
  };
}
