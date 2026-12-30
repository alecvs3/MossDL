// Sandboxed QuickJS (rquickjs) ImageVenue resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function extractImage(text) {
  const m = text.match(/<img[^>]+id=["']main-image["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+src=["']([^"']+)["'][^>]*id=["']main-image["']/i) ||
            text.match(/id=["']main-image["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+data-toggle=["']full["'][^>]*src=["']([^"']+)["']/i) ||
            text.match(/<img[^>]+src=["']([^"']+)["'][^>]*data-toggle=["']full["']/i) ||
            text.match(/property=["']og:image["'][^>]*content=["']([^"']+)["']/i) ||
            text.match(/content=["']([^"']+)["'][^>]*property=["']og:image["']/i);
  return m ? unescapeHtml(m[1]) : null;
}

function resolve(inputUrl) {
  let resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "imagevenue", message: "ImageVenue image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "imagevenue",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  let text = resp.body || "";
  let finalUrl = resp.url || inputUrl;
  let direct = extractImage(text);

  if (!direct && text.indexOf("Continue to ImageVenue") !== -1) {
    const hdrs = { Referer: finalUrl };
    const sc = (resp.headers && resp.headers["set-cookie"]) || "";
    if (sc) hdrs.Cookie = sc.split(";")[0].trim();
    resp = http.get(finalUrl, { headers: hdrs });
    text = resp.body || "";
    finalUrl = resp.url || finalUrl;
    direct = extractImage(text);
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "imagevenue",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=imagevenue image_not_found",
    };
  }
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
