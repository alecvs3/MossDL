// Sandboxed QuickJS (rquickjs) Yandex.Disk resolver.
function quotePy(s) {
  return encodeURIComponent(String(s || "")).replace(/%2F/g, "/");
}

function resolve(inputUrl) {
  const encodedKey = quotePy(inputUrl);
  const dlApi = "https://cloud-api.yandex.net/v1/disk/public/resources/download?public_key=" + encodedKey;
  const dlResp = http.get(dlApi, { headers: { Accept: "application/json" } });
  if (dlResp.status === 404 || dlResp.status === 410) {
    return { outcome: "not_found", provider: "yandex_disk", message: "Yandex Disk resource not found" };
  }
  if (dlResp.status === 429) {
    return { outcome: "rate_limited", provider: "yandex_disk", message: "Yandex Disk rate limited" };
  }
  if (dlResp.status >= 200 && dlResp.status < 300) {
    const res = JSON.parse(dlResp.body || "{}");
    if (res.href) {
      const infoResp = http.get("https://cloud-api.yandex.net/v1/disk/public/resources?public_key=" + encodedKey, {
        headers: { Accept: "application/json" },
      });
      const info = (infoResp.status >= 200 && infoResp.status < 300) ? JSON.parse(infoResp.body || "{}") : {};
      return {
        items: [{
          source_url: inputUrl,
          direct_url: res.href,
          filename: info.name || "yandex_file",
          size: typeof info.size === "number" ? info.size : null,
          accept_ranges: true,
          item_id: info.resource_id || inputUrl,
        }],
      };
    }
  }

  const listResp = http.get("https://cloud-api.yandex.net/v1/disk/public/resources?public_key=" + encodedKey + "&limit=100", {
    headers: { Accept: "application/json" },
  });
  if (listResp.status === 404 || listResp.status === 410) {
    return { outcome: "not_found", provider: "yandex_disk", message: "Yandex Disk resource not found" };
  }
  const data = JSON.parse(listResp.body || "{}");
  const embedded = (data._embedded && data._embedded.items) || [];
  const items = [];
  for (let i = 0; i < embedded.length; i++) {
    const node = embedded[i];
    if (node.type === "dir") continue;
    items.push({
      source_url: inputUrl,
      direct_url: node.file || null,
      filename: node.name || "item",
      size: typeof node.size === "number" ? node.size : null,
      accept_ranges: true,
      item_id: node.resource_id || node.name || String(i),
      relative_path: node.name || null,
    });
  }
  if (items.length) return { items: items };
  return {
    outcome: "fallback_to_python",
    provider: "yandex_disk",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=yandex_disk no_downloadable_items",
  };
}
