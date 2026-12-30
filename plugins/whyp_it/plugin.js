// Sandboxed QuickJS (rquickjs) Whyp.it audio resolver.
function sanitize(s) {
  return String(s || "whyp_track").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function resolve(inputUrl) {
  const m = inputUrl.match(/whyp\.it\/tracks\/(\d+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "whyp_it",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=whyp_it unsupported_url",
    };
  }
  const trackId = m[1];
  const resp = http.get("https://api.whyp.it/api/tracks/" + encodeURIComponent(trackId), {
    headers: { Accept: "application/json", Referer: "https://whyp.it/" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "whyp_it", message: "Whyp.it track not found" };
  }
  const parsed = JSON.parse(resp.body || "{}");
  const track = parsed.track || parsed;
  const direct = track.lossless_url || track.lossy_url || track.audio_url;
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "whyp_it",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=whyp_it missing_audio_url",
    };
  }

  const extM = direct.split("?")[0].match(/\.([a-z0-9]{2,5})$/i);
  const ext = extM ? "." + extM[1].toLowerCase() : ".mp3";
  const base = sanitize(track.title || ("track_" + trackId));
  const filename = /\.[a-z0-9]{2,5}$/i.test(base) ? base : base + ext;
  const size = track.lossless_url
    ? (typeof track.lossless_size === "number" ? track.lossless_size : null)
    : (typeof track.lossy_size === "number" ? track.lossy_size : null);

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: size,
      headers: { Referer: "https://whyp.it/" },
      accept_ranges: true,
      item_id: String(track.id || trackId),
    }],
  };
}
