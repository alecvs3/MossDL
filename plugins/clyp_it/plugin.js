// Sandboxed QuickJS (rquickjs) Clyp.it resolver.
function sanitize(s) {
  return String(s || "audio").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function resolve(inputUrl) {
  const m = inputUrl.match(/clyp\.it\/([A-Za-z0-9_-]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "clyp_it",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=clyp_it unsupported_url",
    };
  }
  const clipId = m[1];
  const resp = http.get("https://api.clyp.it/" + encodeURIComponent(clipId), {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "clyp_it", message: "Clyp.it audio not found" };
  }
  const data = JSON.parse(resp.body || "{}");
  const direct = data.SecureMp3Url || data.Mp3Url || data.SecureOggUrl || data.OggUrl;
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "clyp_it",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=clyp_it missing_audio_url",
    };
  }
  const ext = direct.toLowerCase().indexOf(".ogg") !== -1 ? ".ogg" : ".mp3";
  const base = sanitize(data.Title || clipId);
  const filename = /\.(mp3|ogg|wav|m4a)$/i.test(base) ? base : base + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: null,
      accept_ranges: true,
      item_id: data.AudioFileId || clipId,
    }],
  };
}
