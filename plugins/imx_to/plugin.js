// Sandboxed QuickJS (rquickjs) Imx.to resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function extractImage(text) {
  const pats = [
    /<img[^>]+class=["'][^"']*centred[^"']*["'][^>]*src=["']([^"']+)["']/i,
    /<img[^>]+src=["']([^"']+)["'][^>]*class=["'][^"']*centred[^"']*["']/i,
    /class=["'][^"']*centred[^"']*["'][^>]*src=["']([^"']+)["']/i,
    /<img[^>]+src=["'](https?:\/\/(?:image|i)\.imx\.to\/[^"']+)["']/i,
    /src=["']([^"']*(?:imx\.to\/upload|imx\.to\/i\/)[^"']+)["']/i,
  ];
  for (let i = 0; i < pats.length; i++) {
    const m = text.match(pats[i]);
    if (m) {
      const direct = unescapeHtml(m[1]);
      const altM = m[0].match(/alt=["']([^"']+)["']/i);
      const altName = altM ? unescapeHtml(altM[1]).trim() : null;
      return { direct: direct, altName: altName };
    }
  }
  return null;
}

function resolve(inputUrl) {
  let resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "imx_to", message: "Imx.to image not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "imx_to",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  let text = resp.body || "";
  let finalUrl = resp.url || inputUrl;
  let found = extractImage(text);

  if (!found && (text.indexOf("imgContinue") !== -1 || text.indexOf("imgToken") !== -1)) {
    const params = ["imgContinue=" + encodeURIComponent("Continue to your image")];
    const tokM = text.match(/name=["']imgToken["'][^>]*value=["']([^"']+)["']/i);
    if (tokM) params.push("imgToken=" + encodeURIComponent(tokM[1]));
    if (text.indexOf('name="imgJs"') !== -1 || text.indexOf("name='imgJs'") !== -1) {
      params.push("imgJs=");
    }
    const postHdrs = {
      "Content-Type": "application/x-www-form-urlencoded",
      Referer: finalUrl,
    };
    const sc = (resp.headers && resp.headers["set-cookie"]) || "";
    if (sc) postHdrs.Cookie = sc.split(";")[0].trim();
    resp = http.post(finalUrl, { headers: postHdrs, body: params.join("&") });
    text = resp.body || "";
    finalUrl = resp.url || finalUrl;
    found = extractImage(text);
  }

  if (!found || !found.direct) {
    return {
      outcome: "fallback_to_python",
      provider: "imx_to",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=imx_to image_not_found",
    };
  }
  const segs = found.direct.split("?")[0].split("/").filter(Boolean);
  const fname = (found.altName && found.altName.indexOf(".") !== -1)
    ? found.altName
    : (segs.length ? decodeURIComponent(segs[segs.length - 1]) : "image.jpg");
  return {
    items: [{
      source_url: inputUrl,
      direct_url: found.direct,
      filename: fname,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
