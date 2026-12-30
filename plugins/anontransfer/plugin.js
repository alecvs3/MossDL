// Sandboxed QuickJS (rquickjs) AnonTransfer resolver.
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
    return { outcome: "not_found", provider: "anontransfer", message: "AnonTransfer file not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "anontransfer",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const m = text.match(/href=["']([^"']*\/(?:download|uploads)\/[^"']+)["']/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "anontransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=anontransfer download_link_not_found",
    };
  }
  const direct = url.resolve(finalUrl, unescapeHtml(m[1]));
  const parts = direct.split("?")[0].split("/").filter(Boolean);
  const fname = parts.length ? decodeURIComponent(parts[parts.length - 1]) : "anontransfer_file";
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      accept_ranges: true,
    }],
  };
}
