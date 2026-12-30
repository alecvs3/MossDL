// Sandboxed QuickJS (rquickjs) Flickr photo resolver.
function sanitize(s) {
  return String(s || "flickr_photo").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "flickr", message: "Flickr photo not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const idM = finalUrl.match(/\/photos\/[^/]+\/(\d+)/i);
  const photoId = idM ? idM[1] : null;

  let title = "";
  const titleM = body.match(/"_flickrModelRegistry"\s*:\s*"photo-models"[\s\S]{0,400}?"title"\s*:\s*"([^"]+)"/);
  if (titleM) title = titleM[1];

  // Prefer highest resolution staticflickr URLs (o, k, h, b, c, z)
  const matches = body.match(/(?:https?:)?\\?\/\\?\/live\.staticflickr\.com\\?\/[0-9]+\\?\/[0-9]+_[a-f0-9]+(?:_[a-z0-9]+)?\.(?:jpg|jpeg|png|gif|webp)/gi) || [];
  let bestUrl = null;
  let bestScore = -1;
  const order = { "_o": 6, "_6k": 6, "_5k": 5, "_4k": 5, "_3k": 4, "_k": 4, "_h": 3, "_b": 2, "_c": 1 };
  for (let i = 0; i < matches.length; i++) {
    const clean = matches[i].replace(/\\\//g, "/");
    const abs = clean.startsWith("http") ? clean : "https:" + (clean.startsWith("//") ? clean : "//" + clean);
    let score = 0;
    const keys = Object.keys(order);
    for (let k = 0; k < keys.length; k++) {
      if (abs.indexOf(keys[k] + ".") !== -1) {
        score = order[keys[k]];
        break;
      }
    }
    if (photoId && abs.indexOf("/" + photoId + "_") !== -1) score += 10;
    if (score > bestScore) {
      bestScore = score;
      bestUrl = abs;
    }
  }

  if (!bestUrl) {
    const og = html.selectOne(body, "meta[property='og:image']");
    if (og && og.attrs && og.attrs.content) bestUrl = og.attrs.content;
  }

  if (!bestUrl) {
    return {
      outcome: "fallback_to_python",
      provider: "flickr",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=flickr image_url_not_found",
    };
  }

  const extM = bestUrl.match(/\.([a-z0-9]{3,4})(?:\?|$)/i);
  const ext = extM ? "." + extM[1].toLowerCase() : ".jpg";
  const base = sanitize(title || photoId || "flickr_photo");
  const filename = /\.[a-z0-9]{3,4}$/i.test(base) ? base : base + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: bestUrl,
      filename: filename,
      size: null,
      headers: { Referer: "https://www.flickr.com/" },
      accept_ranges: true,
      item_id: photoId,
    }],
  };
}
