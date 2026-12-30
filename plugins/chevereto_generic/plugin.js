// Sandboxed QuickJS (rquickjs) Chevereto generic resolver.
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
    return { outcome: "not_found", provider: "chevereto_generic", message: "Chevereto image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "chevereto_generic",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const m = text.match(/id=["']image-viewer["'][^>]*>[\s\S]*?<img[^>]+src=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+src=["']([^"']+)["'][^>]*id=["']image-viewer-full["']/i) ||
            text.match(/property=["']og:image["'][^>]*content=["']([^"']+)["']/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "chevereto_generic",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=chevereto_generic image_link_not_found",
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
