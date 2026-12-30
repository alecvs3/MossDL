// Sandboxed QuickJS (rquickjs) Streamable resolver.
function sanitize(s) {
  return String(s || "streamable").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function normalizeUrl(u) {
  let s = String(u || "").trim();
  s = s.replace(/^https?:(?=https?:\/\/)/i, "");
  if (s.startsWith("//")) s = "https:" + s;
  return s;
}

function resolve(inputUrl) {
  const m = inputUrl.match(/streamable\.com\/(?:e\/|o\/|s\/)?([A-Za-z0-9]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "streamable",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=streamable unsupported_url",
    };
  }
  const code = m[1];
  const resp = http.get("https://api.streamable.com/videos/" + encodeURIComponent(code), {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "streamable", message: "Streamable video not found" };
  }
  const data = JSON.parse(resp.body || "{}");
  const files = data.files || {};
  const mp4 = files.mp4 || files["mp4-mobile"] || Object.values(files)[0];
  const rawDirect = mp4 && mp4.url ? normalizeUrl(mp4.url) : null;
  if (!rawDirect) {
    return {
      outcome: "fallback_to_python",
      provider: "streamable",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=streamable missing_mp4_url",
    };
  }

  const base = sanitize(data.title || code);
  const filename = /\.(mp4|webm)$/i.test(base) ? base : base + ".mp4";

  return {
    items: [{
      source_url: inputUrl,
      direct_url: rawDirect,
      filename: filename,
      size: typeof mp4.size === "number" ? mp4.size : null,
      headers: { Referer: "https://streamable.com/" },
      accept_ranges: true,
      item_id: code,
    }],
  };
}
