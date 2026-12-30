// Sandboxed QuickJS (rquickjs) NitroFlare resolver.
function resolve(inputUrl) {
  const m = inputUrl.match(/nitroflare\.com\/view\/([A-Za-z0-9_-]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "nitroflare",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=nitroflare unsupported_url",
    };
  }
  const fileId = m[1];
  const apiUrl = "https://nitroflare.com/api/v2/getFileInfo?files=" + encodeURIComponent(fileId);
  const resp = http.get(apiUrl, { headers: { Accept: "application/json" } });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "nitroflare", message: "NitroFlare file not found" };
  }
  const parsed = JSON.parse(resp.body || "{}");
  const files = parsed && parsed.result && parsed.result.files;
  const info = files ? (files[fileId] || Object.values(files)[0]) : null;
  if (!info || info.status === "offline" || info.status === "deleted") {
    return { outcome: "not_found", provider: "nitroflare", message: "NitroFlare file offline" };
  }
  if (info.premiumOnly) {
    return {
      outcome: "provider_mapped_error",
      provider: "nitroflare",
      category: "premium_only",
      status: 403,
      message: "NitroFlare file requires a premium account (" + (info.name || fileId) + ")",
    };
  }
  // `url` is usually the page itself, not the file.
  const direct = [info.downloadUrl, info.url].find((u) => u && !/nitroflare\.com\/view\//i.test(u));
  if (direct) {
    return {
      items: [{
        source_url: inputUrl,
        direct_url: direct,
        filename: info.name || (fileId + ".bin"),
        size: info.size ? parseInt(String(info.size), 10) : null,
        accept_ranges: true,
        item_id: fileId,
      }],
    };
  }
  return {
    outcome: "needs_user",
    provider: "nitroflare",
    kind: "browser_handoff",
    message: "Continue NitroFlare download in browser",
    details: { url: inputUrl, filename: info.name || fileId, size: info.size ? parseInt(String(info.size), 10) : null },
  };
}
