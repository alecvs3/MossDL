// Sandboxed QuickJS (rquickjs) Vipr resolver.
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
    return { outcome: "not_found", provider: "vipr", message: "Vipr media not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "vipr",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const m = text.match(/<source[^>]+src=["']([^"']+)["']/i) ||
            text.match(/property=["']og:video["'][^>]*content=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+class=["'][^"']*\bpic\b[^"']*["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+src=["']([^"']+)["'][^>]*class=["'][^"']*\bpic\b[^"']*["']/i) ||
            text.match(/<img[^>]+src=["'](https?:\/\/[^"']*vipr\.im\/i\/[^"']+)["']/i) ||
            text.match(/property=["']og:image["'][^>]*content=["']([^"']+)["']/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "vipr",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=vipr media_not_found",
    };
  }
  const direct = url.resolve(finalUrl, unescapeHtml(m[1]));
  const parts = direct.split("?")[0].split("/").filter(Boolean);
  let fname = parts.length ? parts[parts.length - 1] : "vipr-media";
  try { fname = decodeURIComponent(fname); } catch (_) {}
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname || "vipr-media",
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
