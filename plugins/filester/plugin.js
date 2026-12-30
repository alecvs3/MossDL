// Sandboxed QuickJS (rquickjs) Filester resolver.
function resolve(inputUrl) {
  const pathM = inputUrl.match(/^https?:\/\/[^/]+(\/[^?#]*)/i);
  const path = pathM ? pathM[1] : "";
  const parts = path.split("/").filter(Boolean);

  if (parts.length && parts[0] === "f") {
    const page = http.get(inputUrl);
    if (page.status === 404 || page.status === 410) {
      return { outcome: "not_found", provider: "filester", message: "Filester folder not found" };
    }
    const text = page.body || "";
    const items = [];
    const rx = /class=["'][^"']*file-item[^"']*["'][^>]*onclick=["'][^"']*['"]([A-Za-z0-9_-]+)['"]/g;
    let m;
    while ((m = rx.exec(text)) !== null) {
      const slug = m[1];
      items.push({
        source_url: inputUrl,
        direct_url: "https://filester.me/d/" + slug,
        filename: "filester-" + slug,
        accept_ranges: true,
        item_id: slug,
      });
    }
    if (items.length) return { items: items };
  }

  const slug = parts.length ? parts[parts.length - 1] : "";
  if (!slug) {
    return {
      outcome: "fallback_to_python",
      provider: "filester",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=filester missing_slug",
    };
  }
  const resp = http.post("https://filester.me/v2/api/public/download", {
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ file_slug: slug }),
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "filester", message: "Filester file not found" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "filester",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=filester api_http_" + resp.status,
    };
  }

  const data = JSON.parse(resp.body || "{}");
  const server = String(data.server || "").replace(/\/+$/, "");
  const filePath = String(data.file || "").replace(/^\/+/, "");
  const token = String(data.token || "");
  if (!server || !filePath || !token) {
    return {
      outcome: "fallback_to_python",
      provider: "filester",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=filester missing_download_fields",
    };
  }
  const direct = server + "/v2/" + filePath + "?token=" + token + "&download=true";
  const fparts = filePath.split("/");
  const fname = data.name || fparts[fparts.length - 1] || slug;
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      accept_ranges: true,
      item_id: slug,
    }],
  };
}
