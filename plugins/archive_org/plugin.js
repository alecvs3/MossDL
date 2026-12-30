// Sandboxed QuickJS (rquickjs) Internet Archive (archive.org) resolver.
function resolve(inputUrl) {
  const pathM = inputUrl.match(/^https?:\/\/[^/]+(\/[^?#]*)?/i);
  const path = (pathM && pathM[1]) || "/";
  const parts = path.split("/").filter(Boolean);

  if (parts.length >= 3 && parts[0] === "download") {
    const fname = decodeURIComponent(parts[parts.length - 1]);
    return {
      items: [{
        source_url: inputUrl,
        direct_url: inputUrl,
        filename: fname,
        accept_ranges: true,
        item_id: path,
      }],
    };
  }

  const identifier = parts.length >= 2 ? parts[1] : (parts[0] || "");
  if (!identifier) {
    return {
      outcome: "fallback_to_python",
      provider: "archive_org",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=archive_org missing_identifier",
    };
  }

  const resp = http.get("https://archive.org/metadata/" + identifier, {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "archive_org", message: "Internet Archive item not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "archive_org", message: "Internet Archive rate limited" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "archive_org",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=archive_org metadata_http_" + resp.status,
    };
  }

  const meta = JSON.parse(resp.body || "{}");
  const files = Array.isArray(meta.files) ? meta.files : [];
  const items = [];
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    if (!f || !f.name) continue;
    const fname = String(f.name);
    const clean = fname.replace(/^\/+/, "");
    const size = f.size != null && /^\d+$/.test(String(f.size)) ? parseInt(String(f.size), 10) : null;
    items.push({
      source_url: inputUrl,
      direct_url: "https://archive.org/download/" + identifier + "/" + clean.split("/").map(encodeURIComponent).join("/"),
      filename: fname,
      size: size,
      accept_ranges: true,
      item_id: fname,
      relative_path: clean,
    });
  }
  if (!items.length) {
    return { outcome: "not_found", provider: "archive_org", message: "Internet Archive item has no files" };
  }
  return { items: items };
}
