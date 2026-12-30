// Sandboxed QuickJS (rquickjs) Twitter / X media resolver via FxTwitter API.
function resolve(inputUrl) {
  const m = inputUrl.match(/(?:twitter\.com|x\.com|fxtwitter\.com|vxtwitter\.com)\/(?:[^/]+\/)?status(?:es)?\/(\d+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "twitter",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=twitter unsupported_url",
    };
  }
  const statusId = m[1];
  const resp = http.get("https://api.fxtwitter.com/2/status/" + encodeURIComponent(statusId), {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "twitter", message: "Tweet not found" };
  }
  const parsed = JSON.parse(resp.body || "{}");
  const tweet = parsed.status || parsed.tweet || {};
  const media = tweet.media || {};
  const list = Array.isArray(media.all)
    ? media.all
    : [].concat(media.videos || [], media.photos || []);

  const items = [];
  for (let i = 0; i < list.length; i++) {
    const entry = list[i];
    if (!entry || !entry.url) continue;
    const direct = entry.url;
    const isVideo = entry.type === "video" || entry.type === "gif";
    const extM = direct.split("?")[0].match(/\.([a-z0-9]{3,4})$/i);
    const ext = extM ? "." + extM[1].toLowerCase() : (isVideo ? ".mp4" : ".jpg");
    const filename = "twitter_" + statusId + "_" + (i + 1) + ext;
    items.push({
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: null,
      accept_ranges: true,
      item_id: entry.id ? String(entry.id) : (statusId + "_" + (i + 1)),
    });
  }

  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "twitter",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=twitter no_media_in_status",
    };
  }
  return { items: items };
}
