// Sandboxed QuickJS (rquickjs) Imgur resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "imgur", message: "Imgur item not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const seen = {};
  const items = [];

  function addMedia(rawUrl) {
    if (!rawUrl) return;
    const abs = url.resolve(finalUrl, rawUrl.replace(/\\\//g, "/"));
    if (!/^https?:\/\/i\.imgur\.com\/[A-Za-z0-9]+\.(?:mp4|webm|gif|png|jpg|jpeg|webp)/i.test(abs)) return;
    if (seen[abs]) return;
    seen[abs] = true;
    const filename = abs.split("?")[0].split("/").pop() || "imgur.jpg";
    items.push({
      source_url: inputUrl,
      direct_url: abs,
      filename: filename,
      size: null,
      headers: { Referer: "https://imgur.com/" },
      accept_ranges: true,
    });
  }

  // Prefer mp4/video over thumbnail jpg if present in page HTML/meta
  const mp4Matches = body.match(/https?:\/\/i\.imgur\.com\/[A-Za-z0-9]+\.mp4/gi) || [];
  for (let i = 0; i < mp4Matches.length; i++) addMedia(mp4Matches[i]);

  if (items.length === 0) {
    const imgMatches = body.match(/https?:\/\/i\.imgur\.com\/[A-Za-z0-9]+\.(?:jpg|jpeg|png|gif|webp)/gi) || [];
    for (let i = 0; i < imgMatches.length; i++) addMedia(imgMatches[i]);
  }

  if (items.length === 0) {
    const meta = html.selectOne(body, "meta[property='og:video'], meta[property='og:image'], meta[name='twitter:image']");
    if (meta && meta.attrs && meta.attrs.content) addMedia(meta.attrs.content);
  }

  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "imgur",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=imgur media_not_found",
    };
  }
  return { items: items };
}
