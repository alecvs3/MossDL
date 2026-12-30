// Sandboxed QuickJS (rquickjs) Pinterest pin resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "pinterest", message: "Pinterest pin not found" };
  }
  const body = resp.body || "";

  const pinIdM = inputUrl.match(/\/pin\/(\d+)/i);
  const pinId = pinIdM ? pinIdM[1] : "pin";

  // Check og:image first to identify the main pin hash, then upgrade to /originals/ if present.
  let direct = null;
  const ogImg = html.selectOne(body, "meta[property='og:image'], meta[name='og:image']");
  const ogUrl = ogImg && ogImg.attrs && ogImg.attrs.content ? ogImg.attrs.content : "";

  // Check for Pinterest video first
  const vidM = body.match(/https:\/\/v1?\.pinimg\.com\/videos\/[^\s"'<>\\]+\.(?:mp4|m3u8)/i);
  if (vidM) {
    direct = vidM[0];
  } else if (ogUrl) {
    const hashM = ogUrl.match(/\/([0-9a-f]{2}\/[0-9a-f]{2}\/[0-9a-f]{2}\/[0-9a-f]{16,})\.[a-z]+/i);
    if (hashM) {
      const origRe = new RegExp("https:\\/\\/i\\.pinimg\\.com\\/originals\\/" + hashM[1].replace(/\//g, "\\/") + "\\.(?:png|jpg|jpeg|webp|gif)", "i");
      const origM = body.match(origRe);
      direct = origM ? origM[0] : ogUrl;
    } else {
      direct = ogUrl;
    }
  }

  if (!direct) {
    const anyOrig = body.match(/https:\/\/i\.pinimg\.com\/originals\/[0-9a-f]{2}\/[0-9a-f]{2}\/[0-9a-f]{2}\/[0-9a-f]+\.(?:png|jpg|jpeg|webp|gif)/i);
    if (anyOrig) direct = anyOrig[0];
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "pinterest",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=pinterest media_not_found",
    };
  }

  const extM = direct.split("?")[0].match(/\.([a-z0-9]{3,4})$/i);
  const ext = extM ? "." + extM[1].toLowerCase() : ".jpg";
  const filename = "pinterest_" + pinId + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: null,
      headers: { Referer: "https://www.pinterest.com/" },
      accept_ranges: true,
      item_id: pinId,
    }],
  };
}
