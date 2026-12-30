// Sandboxed QuickJS (rquickjs) Cyberdrop resolver.
function isCyberdropHost(u) {
  const m = String(u || "").match(/^https?:\/\/([^/]+)/i);
  if (!m) return false;
  const h = m[1].toLowerCase();
  return h.indexOf("cyberdrop.me") !== -1 ||
         h.indexOf("cyberdrop.to") !== -1 ||
         h.indexOf("cyberdrop.cr") !== -1 ||
         h.indexOf("cyberdrop.cc") !== -1;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "cyberdrop", message: "Cyberdrop page not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "cyberdrop",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const isAlbum = /\/(?:a|album)\//i.test(inputUrl);
  const links = html.select(text, "a[href]");
  const seen = {};
  const items = [];

  for (let i = 0; i < links.length; i++) {
    const href = links[i].attrs && links[i].attrs.href;
    if (!href) continue;
    const abs = url.resolve(finalUrl, href);
    if (!isCyberdropHost(abs) || seen[abs]) continue;
    seen[abs] = true;
    const low = abs.toLowerCase();
    if (isAlbum) {
      if (low.indexOf("/a/") !== -1 || low.indexOf("/f/") !== -1 ||
          /\.(?:jpg|jpeg|png|mp4|zip|mkv)(?:$|\?)/i.test(low)) {
        const segs = abs.split("?")[0].split("/").filter(Boolean);
        let name = segs.length ? segs[segs.length - 1] : ("file-" + items.length);
        try { name = decodeURIComponent(name); } catch (_) {}
        items.push({
          source_url: inputUrl,
          direct_url: abs,
          filename: name,
          accept_ranges: true,
          item_id: "cyberdrop:" + items.length + ":" + abs,
        });
      }
    } else {
      const segs = abs.split("?")[0].split("/").filter(Boolean);
      const leaf = segs.length ? segs[segs.length - 1] : "";
      if (low.indexOf("/f/") !== -1 || leaf.indexOf(".") !== -1) {
        let name = leaf || "download";
        try { name = decodeURIComponent(name); } catch (_) {}
        return {
          items: [{
            source_url: inputUrl,
            direct_url: abs,
            filename: name,
            accept_ranges: true,
          }],
        };
      }
    }
  }

  if (items.length) return { items: items };
  return {
    outcome: "fallback_to_python",
    provider: "cyberdrop",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=cyberdrop no_downloadable_files",
  };
}
