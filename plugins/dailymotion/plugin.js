// Sandboxed QuickJS (rquickjs) Dailymotion resolver.
function sanitize(s) {
  return String(s || "video").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function resolve(inputUrl) {
  const m = inputUrl.match(/(?:dailymotion\.com\/(?:video|embed\/video)|dai\.ly)\/([A-Za-z0-9]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "dailymotion",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=dailymotion unsupported_url",
    };
  }
  const videoId = m[1];
  const resp = http.get("https://www.dailymotion.com/player/metadata/video/" + encodeURIComponent(videoId), {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "dailymotion", message: "Dailymotion video not found" };
  }
  const data = JSON.parse(resp.body || "{}");
  if (data.error) {
    return { outcome: "not_found", provider: "dailymotion", message: String(data.error.title || "Video unavailable") };
  }

  let direct = null;
  let ext = ".mp4";
  const qualities = data.qualities || {};
  const qKeys = ["1080", "720", "480", "380", "240", "auto"];
  for (let i = 0; i < qKeys.length && !direct; i++) {
    const arr = qualities[qKeys[i]];
    if (!Array.isArray(arr)) continue;
    for (let j = 0; j < arr.length; j++) {
      const entry = arr[j];
      if (entry && entry.url) {
        direct = entry.url;
        if (entry.type && entry.type.toLowerCase().indexOf("mpegurl") !== -1) {
          ext = ".m3u8";
        }
        break;
      }
    }
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "dailymotion",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=dailymotion missing_stream_url",
    };
  }

  const base = sanitize(data.title || videoId);
  const filename = /\.(mp4|m3u8|webm)$/i.test(base) ? base : base + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: null,
      headers: { Referer: "https://www.dailymotion.com/" },
      accept_ranges: true,
      item_id: videoId,
    }],
  };
}
