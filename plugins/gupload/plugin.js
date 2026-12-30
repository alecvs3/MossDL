// Sandboxed QuickJS (rquickjs) GUpload resolver.
const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function b64ToBytes(str) {
  const clean = String(str || "").replace(/[^A-Za-z0-9+/=]/g, "");
  const out = [];
  for (let i = 0; i < clean.length; i += 4) {
    const c1 = B64_CHARS.indexOf(clean[i]);
    const c2 = B64_CHARS.indexOf(clean[i + 1]);
    const c3 = clean[i + 2] === "=" ? -1 : B64_CHARS.indexOf(clean[i + 2]);
    const c4 = clean[i + 3] === "=" ? -1 : B64_CHARS.indexOf(clean[i + 3]);
    if (c1 < 0 || c2 < 0) break;
    out.push(((c1 << 2) | (c2 >> 4)) & 255);
    if (c3 >= 0) out.push((((c2 & 15) << 4) | (c3 >> 2)) & 255);
    if (c4 >= 0) out.push((((c3 & 3) << 6) | c4) & 255);
  }
  return out;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "gupload", message: "GUpload video not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "gupload",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const m = text.match(/var\s+_cfg\s*=\s*['"]([^'"]+)['"]/);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "gupload",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gupload cfg_not_found",
    };
  }
  const rawCfg = m[1];
  const tilde = rawCfg.indexOf("~");
  const payload = tilde >= 0 ? rawCfg.slice(tilde + 1) : rawCfg;
  const key = "G7#kP!2qZxV9mRwL";
  const bytes = b64ToBytes(payload);
  let decrypted = "";
  for (let i = 0; i < bytes.length; i++) {
    decrypted += String.fromCharCode(bytes[i] ^ key.charCodeAt(i % key.length));
  }
  let cfg;
  try { cfg = JSON.parse(decrypted); } catch (_) {
    return {
      outcome: "fallback_to_python",
      provider: "gupload",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gupload invalid_decrypted_cfg",
    };
  }
  const videoUrl = cfg && cfg.videoUrl;
  if (!videoUrl) {
    return {
      outcome: "fallback_to_python",
      provider: "gupload",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gupload missing_video_url",
    };
  }
  const segs = videoUrl.split("?")[0].split("/").filter(Boolean);
  const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "video.mp4";
  return {
    items: [{
      source_url: inputUrl,
      direct_url: videoUrl,
      filename: fname,
      accept_ranges: true,
    }],
  };
}
