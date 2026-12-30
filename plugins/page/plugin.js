// Sandboxed QuickJS (rquickjs) HTML directory / page link extractor.
const FILE_EXT_RE = /\.(?:zip|rar|7z|tar|gz|tgz|xz|bz2|zst|exe|msi|dmg|pkg|deb|rpm|appimage|iso|img|bin|apk|pdf|mp4|mkv|webm|mov|avi|mp3|flac|wav|ogg|m4a|jpg|jpeg|png|gif|webp|svg|asc|sig|sha256|txt|csv|json|xml|whl)$/i;

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "page", message: "Page not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const anchors = html.select(body, "a[href]");
  const seen = {};
  const items = [];

  for (let i = 0; i < anchors.length; i++) {
    const href = anchors[i].attrs && anchors[i].attrs.href;
    if (!href || href === "../" || href.startsWith("#") || href.startsWith("javascript:") || href.startsWith("mailto:")) {
      continue;
    }
    const abs = url.resolve(finalUrl, href);
    if (!/^https?:\/\//i.test(abs)) continue;
    const cleanPath = abs.split("?")[0].split("#")[0];
    if (cleanPath.endsWith("/")) continue;
    if (!FILE_EXT_RE.test(cleanPath)) continue;
    if (seen[abs]) continue;
    seen[abs] = true;

    const filename = decodeURIComponent(cleanPath.split("/").pop() || "file.bin");
    items.push({
      source_url: inputUrl,
      direct_url: abs,
      filename: filename,
      size: null,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    });
  }

  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "page",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=page no_downloadable_links",
    };
  }
  return { items: items };
}
