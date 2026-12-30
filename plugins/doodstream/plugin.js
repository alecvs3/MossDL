// Sandboxed QuickJS (rquickjs) Doodstream resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  let resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "doodstream", message: "Doodstream video not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "doodstream",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  let text = resp.body || "";
  let finalUrl = resp.url || inputUrl;
  let m = text.match(/\/pass_md5\/[^"'\s]+/);
  if (!m) {
    const iframeM = text.match(/<iframe[^>]+src=["'](\/e\/[^"']+)["']/i);
    if (iframeM) {
      const embedUrl = url.resolve(finalUrl, unescapeHtml(iframeM[1]));
      resp = http.get(embedUrl, { headers: { Referer: finalUrl } });
      text = resp.body || "";
      finalUrl = resp.url || embedUrl;
      m = text.match(/\/pass_md5\/[^"'\s]+/);
    }
  }
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "doodstream",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=doodstream pass_md5_not_found",
    };
  }
  const passPath = m[0];
  const passUrl = url.resolve(finalUrl, passPath);
  const passResp = http.get(passUrl, { headers: { Referer: finalUrl } });
  const baseDirect = String(passResp.body || "").trim();
  if (!baseDirect) {
    return {
      outcome: "fallback_to_python",
      provider: "doodstream",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=doodstream empty_pass_md5",
    };
  }
  const tokM = text.match(/\?token=([^&"'\s]+)/);
  const pathParts = passPath.split("/");
  const token = tokM ? tokM[1] : pathParts[pathParts.length - 1];
  const expiry = Date.now();
  const direct = token
    ? baseDirect + "zzzzzzzzzz?token=" + token + "&expiry=" + expiry
    : baseDirect + "zzzzzzzzzz";
  const finalParts = finalUrl.split("?")[0].split("/").filter(Boolean);
  let fname = finalParts.length ? finalParts[finalParts.length - 1] : "video.mp4";
  if (fname.indexOf(".") === -1) fname += ".mp4";
  const originM = finalUrl.match(/^(https?:\/\/[^/]+)/i);
  const referer = originM ? originM[1] + "/" : finalUrl;
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      headers: { Referer: referer },
      accept_ranges: true,
    }],
  };
}
