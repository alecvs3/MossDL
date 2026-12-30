// Sandboxed QuickJS (rquickjs) WordPress Media API resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  const urlM = inputUrl.match(/^(https?:\/\/[^/]+)(\/[^?#]*)?/i);
  if (!urlM) {
    return {
      outcome: "fallback_to_python",
      provider: "wordpress_media",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=wordpress_media invalid_url",
    };
  }
  const origin = urlM[1];
  const path = urlM[2] || "/";

  if (path.indexOf("/wp-content/uploads/") !== -1) {
    const segs = path.split("/").filter(Boolean);
    return {
      items: [{
        source_url: inputUrl,
        direct_url: inputUrl,
        filename: segs.length ? decodeURIComponent(segs[segs.length - 1]) : "media",
        accept_ranges: true,
        item_id: path,
      }],
    };
  }

  const resp = http.get(origin + "/wp-json/wp/v2/media?per_page=20", {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "wordpress_media", message: "WordPress media API not found" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "wordpress_media",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=wordpress_media api_http_" + resp.status,
    };
  }

  let data = JSON.parse(resp.body || "[]");
  if (data && !Array.isArray(data) && typeof data === "object") {
    data = Array.isArray(data.data) ? data.data : [data];
  }
  const items = [];
  for (let i = 0; i < data.length; i++) {
    const m = data[i];
    if (!m || typeof m !== "object") continue;
    const guid = (m.guid && typeof m.guid === "object") ? m.guid : {};
    const details = (m.media_details && typeof m.media_details === "object") ? m.media_details : {};
    const sizes = (details.sizes && typeof details.sizes === "object") ? details.sizes : {};
    const full = (sizes.full && typeof sizes.full === "object") ? sizes.full : {};
    const rawDirect = m.source_url || guid.rendered || full.source_url;
    if (!rawDirect) continue;
    const direct = unescapeHtml(String(rawDirect).trim());
    const segs = direct.split("?")[0].split("/").filter(Boolean);
    const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : ("wp-media-" + (m.id || i));
    items.push({
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      accept_ranges: true,
      item_id: String(m.id || fname),
    });
  }
  if (items.length) return { items: items };
  return {
    outcome: "fallback_to_python",
    provider: "wordpress_media",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=wordpress_media no_media_items",
  };
}
