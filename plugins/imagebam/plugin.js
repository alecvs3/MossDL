// Sandboxed QuickJS (rquickjs) ImageBam resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function extractImage(text) {
  const m = text.match(/<img[^>]+class=["'][^"']*main-image[^"']*["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+src=["']([^"']+)["'][^>]*class=["'][^"']*main-image[^"']*["']/i) ||
            text.match(/class=["'][^"']*main-image[^"']*["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/property=["']og:image["'][^>]*content=["']([^"']+)["']/i) ||
            text.match(/content=["']([^"']+)["'][^>]*property=["']og:image["']/i);
  return m ? unescapeHtml(m[1]) : null;
}

function resolve(inputUrl) {
  let resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "imagebam", message: "ImageBam image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "imagebam",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  let text = resp.body || "";
  let finalUrl = resp.url || inputUrl;
  let direct = extractImage(text);

  if (!direct && (text.indexOf('data-shown="inter"') !== -1 || text.indexOf("sfw_inter") !== -1 || text.indexOf("nsfw_inter") !== -1)) {
    resp = http.get(finalUrl, {
      headers: { Cookie: "sfw_inter=1; nsfw_inter=1", Referer: finalUrl },
    });
    text = resp.body || "";
    finalUrl = resp.url || finalUrl;
    direct = extractImage(text);
  }

  if (direct) {
    const segs = direct.split("?")[0].split("/").filter(Boolean);
    const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "image.jpg";
    return {
      items: [{
        source_url: inputUrl,
        direct_url: direct,
        filename: fname,
        accept_ranges: true,
      }],
    };
  }

  const items = [];
  const seen = {};
  const rx = /https?:\/\/thumbs(\d+)\.imagebam\.com\/([^"'\s<>\]\[]+?)_t(\.[A-Za-z0-9]+)/gi;
  let m;
  while ((m = rx.exec(text)) !== null) {
    const fullUrl = "https://images" + m[1] + ".imagebam.com/" + m[2] + m[3];
    if (seen[fullUrl]) continue;
    seen[fullUrl] = true;
    const segs = fullUrl.split("/").filter(Boolean);
    items.push({
      source_url: inputUrl,
      direct_url: fullUrl,
      filename: segs[segs.length - 1] || "image.jpg",
      accept_ranges: true,
    });
  }
  if (items.length) return { items: items };

  return {
    outcome: "fallback_to_python",
    provider: "imagebam",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=imagebam image_not_found",
  };
}
