// Sandboxed QuickJS (rquickjs) Google Drive file resolver.
function extractFileId(u) {
  const m1 = u.match(/drive\.google\.com\/file\/d\/([A-Za-z0-9_-]+)/i);
  if (m1) return m1[1];
  const m2 = u.match(/[?&]id=([A-Za-z0-9_-]+)/i);
  if (m2) return m2[1];
  const m3 = u.match(/drive\.google\.com\/uc\?.*?\bid=([A-Za-z0-9_-]+)/i);
  if (m3) return m3[1];
  return null;
}

function resolve(inputUrl) {
  const fileId = extractFileId(inputUrl);
  if (!fileId) {
    return {
      outcome: "fallback_to_python",
      provider: "google-drive",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=google-drive unsupported_url",
    };
  }

  const directUrl =
    "https://drive.usercontent.google.com/download?id=" +
    encodeURIComponent(fileId) +
    "&export=download&confirm=t";

  return {
    items: [{
      source_url: inputUrl,
      direct_url: directUrl,
      filename: fileId,
      size: null,
      accept_ranges: true,
      item_id: fileId,
    }],
  };
}
