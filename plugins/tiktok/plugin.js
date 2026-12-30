// Sandboxed QuickJS (rquickjs) TikTok resolver via TikWM API.
function sanitize(s) {
  return String(s || "tiktok").replace(/[<>:"/\\|?*\r\n]+/g, "_").trim().slice(0, 120);
}

function resolve(inputUrl) {
  const apiUrl = "https://www.tikwm.com/api/?url=" + encodeURIComponent(inputUrl);
  const resp = http.get(apiUrl, { headers: { Accept: "application/json" } });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "tiktok", message: "TikTok video not found" };
  }
  const parsed = JSON.parse(resp.body || "{}");
  const data = parsed && parsed.data;
  if (!data) {
    return {
      outcome: "fallback_to_python",
      provider: "tiktok",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=tiktok empty_api_data",
    };
  }

  const direct = data.hdplay || data.play || data.wmplay;
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "tiktok",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=tiktok missing_video_url",
    };
  }

  const base = sanitize(data.title || data.id || "tiktok");
  const filename = /\.(mp4|webm)$/i.test(base) ? base : base + ".mp4";

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: typeof data.size === "number" ? data.size : null,
      headers: { Referer: "https://www.tiktok.com/" },
      accept_ranges: true,
      item_id: data.id ? String(data.id) : null,
    }],
  };
}
