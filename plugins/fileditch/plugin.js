// Sandboxed QuickJS (rquickjs) FileDitch resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "fileditch", message: "FileDitch file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  let direct = null;
  const candidates = html.select(body, "a.btn-main[href], a.download-button[href], a[download][href], a[href]");
  for (let i = 0; i < candidates.length; i++) {
    const href = candidates[i].attrs && candidates[i].attrs.href;
    if (!href) continue;
    const abs = url.resolve(finalUrl, href);
    if (/fileditch/i.test(abs) && abs !== finalUrl && !/file\.php/i.test(abs)) {
      direct = abs;
      break;
    }
  }
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "fileditch",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=fileditch download_link_not_found",
    };
  }

  // Probe the direct URL (matches cassette verification GET)
  const probe = http.get(direct, { headers: { Referer: finalUrl } });
  const resolvedUrl = (probe && probe.url) ? probe.url : direct;
  const cleanPath = resolvedUrl.split("?")[0].split("#")[0];
  const filename = decodeURIComponent(cleanPath.split("/").pop() || "download.bin");

  return {
    items: [{
      source_url: inputUrl,
      direct_url: resolvedUrl,
      filename: filename,
      size: null,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
