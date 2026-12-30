// Sandboxed QuickJS (rquickjs) TeraBox share resolver.
function extractSurl(u) {
  const m1 = u.match(/\/s\/1([A-Za-z0-9_-]+)/i);
  if (m1) return m1[1];
  const m2 = u.match(/\/s\/([A-Za-z0-9_-]+)/i);
  if (m2) return m2[1];
  const m3 = u.match(/[?&]surl=([A-Za-z0-9_-]+)/i);
  if (m3) return m3[1];
  return null;
}

function resolve(inputUrl) {
  const surl = extractSurl(inputUrl);
  if (!surl) {
    return {
      outcome: "fallback_to_python",
      provider: "terabox",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=terabox unsupported_url",
    };
  }

  const pageUrl = "https://www.1024terabox.com/sharing/link?surl=" + encodeURIComponent(surl);
  const pageResp = http.get(pageUrl);
  if (pageResp.status === 404 || pageResp.status === 410) {
    return { outcome: "not_found", provider: "terabox", message: "TeraBox share not found" };
  }
  const body = pageResp.body || "";
  const tokenM = body.match(/jsToken\s*=\s*["']([^"']+)["']/i) || body.match(/fn%28%22([A-Fa-f0-9]+)%22%29/);
  const jsToken = tokenM ? tokenM[1] : "";

  const listUrl =
    "https://www.1024terabox.com/share/list?app_id=250528&web=1&channel=dubox&clienttype=0" +
    "&jsToken=" + encodeURIComponent(jsToken) +
    "&shorturl=" + encodeURIComponent(surl) +
    "&root=1";

  const listResp = http.get(listUrl, {
    headers: { Accept: "application/json", Referer: pageUrl },
  });
  const data = JSON.parse(listResp.body || "{}");
  const list = Array.isArray(data.list) ? data.list : [];

  const items = [];
  for (let i = 0; i < list.length; i++) {
    const entry = list[i];
    if (!entry || entry.isdir === 1 || entry.isdir === "1") continue;
    if (!entry.dlink) continue;
    items.push({
      source_url: inputUrl,
      direct_url: entry.dlink,
      filename: entry.server_filename || ("file_" + (i + 1) + ".bin"),
      size: typeof entry.size === "number" ? entry.size : (entry.size ? parseInt(String(entry.size), 10) : null),
      headers: { Referer: "https://www.1024terabox.com/" },
      accept_ranges: true,
      item_id: entry.fs_id ? String(entry.fs_id) : null,
      relative_path: entry.path || null,
    });
  }

  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "terabox",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=terabox no_files_in_share",
    };
  }
  return { items: items };
}
