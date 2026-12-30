// Sandboxed QuickJS (rquickjs) Koofr resolver.
function resolve(inputUrl) {
  const clean = inputUrl.split("#")[0].split("?")[0];
  const parts = clean.split("/").filter(Boolean);
  const cid = parts.length ? parts[parts.length - 1] : "";
  if (!cid) {
    return {
      outcome: "fallback_to_python",
      provider: "koofr",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=koofr missing_link_id",
    };
  }

  const resp = http.get("https://app.koofr.net/api/v2/public/links/" + cid, {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "koofr", message: "Koofr link not found" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "koofr",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=koofr api_http_" + resp.status,
    };
  }

  const info = JSON.parse(resp.body || "{}");
  if (info.isOnline === false) {
    return { outcome: "not_found", provider: "koofr", message: "Koofr link is offline or removed" };
  }
  const fileInfo = (info.file && typeof info.file === "object") ? info.file : {};
  const nodeType = fileInfo.type || info.type;
  const referer = "https://app.koofr.net/links/" + cid;

  if (nodeType === "file") {
    const fname = fileInfo.name || info.name || cid;
    const size = typeof fileInfo.size === "number" ? fileInfo.size :
      (typeof info.size === "number" ? info.size : null);
    const direct = "https://app.koofr.net/content/links/" + cid + "/files/get/" +
      encodeURIComponent(fname) + "?path=%2F&force";
    return {
      items: [{
        source_url: inputUrl,
        direct_url: direct,
        filename: fname,
        size: size,
        headers: { Referer: referer },
        accept_ranges: true,
        item_id: cid,
      }],
    };
  }

  const items = [];
  function walk(dirPath) {
    const listUrl = "https://app.koofr.net/api/v2/public/links/" + cid + "/files/list?path=" +
      encodeURIComponent(dirPath).replace(/%2F/g, "/");
    const r = http.get(listUrl, { headers: { Accept: "application/json" } });
    if (r.status !== 200) return;
    const data = JSON.parse(r.body || "{}");
    const files = data.files || [];
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      const fname = f.name || "file";
      const fpath = (dirPath.replace(/\/+$/, "")) + "/" + fname;
      if (f.type === "dir") {
        walk(fpath);
      } else {
        const direct = "https://app.koofr.net/content/links/" + cid + "/files/get/" +
          encodeURIComponent(fname) + "?path=" + encodeURIComponent(fpath).replace(/%2F/g, "/") + "&force";
        items.push({
          source_url: inputUrl,
          direct_url: direct,
          filename: fname,
          size: typeof f.size === "number" ? f.size : null,
          headers: { Referer: referer },
          accept_ranges: true,
          item_id: fpath,
          relative_path: fpath.replace(/^\/+/, ""),
        });
      }
    }
  }
  walk("/");

  if (items.length) return { items: items };
  return { outcome: "not_found", provider: "koofr", message: "Koofr link contains no downloadable files" };
}
