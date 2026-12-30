// Sandboxed QuickJS (rquickjs) VSCO media resolver.
function isCloudflare(resp) {
  if (!resp) return false;
  const hdrs = resp.headers || {};
  if (String(hdrs["cf-mitigated"] || "").toLowerCase() === "challenge") return true;
  if (resp.status === 403 || resp.status === 503) {
    const low = String(resp.body || "").slice(0, 8192).toLowerCase();
    if (
      low.indexOf("attention required") >= 0 ||
      low.indexOf("just a moment") >= 0 ||
      low.indexOf("__cf_chl_") >= 0 ||
      low.indexOf("cloudflare") >= 0
    ) {
      return true;
    }
  }
  return false;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "vsco", message: "VSCO media not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const idM = finalUrl.match(/\/media\/([a-f0-9]+)/i);
  const mediaId = idM ? idM[1] : "vsco_media";

  let direct = null;

  // 1. __PRELOADED_STATE__ JSON (highest fidelity: original videoUrl / responsiveUrl)
  const stateM = body.match(/window\.__PRELOADED_STATE__\s*=\s*(\{[\s\S]+?\})\s*;?\s*<\/script>/);
  if (stateM) {
    try {
      const state = JSON.parse(stateM[1]);
      const byId = state && state.medias && state.medias.byId;
      if (byId && typeof byId === "object") {
        const keys = Object.keys(byId);
        for (let i = 0; i < keys.length; i++) {
          const entry = byId[keys[i]];
          const media = entry && entry.media;
          if (!media) continue;
          if (media.videoUrl) {
            direct = media.videoUrl.startsWith("http") ? media.videoUrl : "https://" + media.videoUrl.replace(/^\/+/, "");
            break;
          }
          if (media.responsiveUrl) {
            direct = media.responsiveUrl.startsWith("http") ? media.responsiveUrl : "https://" + media.responsiveUrl.replace(/^\/+/, "");
            break;
          }
        }
      }
    } catch (_) {}
  }

  // 2. OpenGraph video / image tags
  if (!direct) {
    const ogVid = html.selectOne(body, "meta[property='og:video'], meta[property='og:video:secure_url']");
    if (ogVid && ogVid.attrs && ogVid.attrs.content) {
      direct = ogVid.attrs.content;
    }
  }

  if (!direct) {
    const ogImg = html.selectOne(body, "meta[property='og:image'], meta[property='og:image:secure_url']");
    if (ogImg && ogImg.attrs && ogImg.attrs.content) {
      direct = ogImg.attrs.content;
    }
  }

  // 3. Fallback im.vsco.co URL in body
  if (!direct) {
    const imM = body.match(/(?:https?:)?\/\/im\.vsco\.co\/[^\s"'<>\\]+/i);
    if (imM) {
      direct = imM[0].startsWith("http") ? imM[0] : "https:" + imM[0];
    }
  }

  if (!direct && isCloudflare(resp) && browser.available()) {
    try {
      const solved = browser.solve(inputUrl, { wait_ms: 2000, timeout_ms: 20000 });
      const bHtml = solved.html || "";
      const stM = bHtml.match(/window\.__PRELOADED_STATE__\s*=\s*(\{[\s\S]+?\})\s*;?\s*<\/script>/);
      if (stM) {
        try {
          const st = JSON.parse(stM[1]);
          const byId = st && st.medias && st.medias.byId;
          if (byId) {
            const keys = Object.keys(byId);
            for (let i = 0; i < keys.length; i++) {
              const m = byId[keys[i]] && byId[keys[i]].media;
              if (m && (m.videoUrl || m.responsiveUrl)) {
                const raw = m.videoUrl || m.responsiveUrl;
                direct = raw.startsWith("http") ? raw : "https://" + raw.replace(/^\/+/, "");
                break;
              }
            }
          }
        } catch (_) {}
      }
      if (!direct) {
        const og = html.selectOne(bHtml, "meta[property='og:video'], meta[property='og:image']");
        if (og && og.attrs && og.attrs.content) direct = og.attrs.content;
      }
      if (!direct) {
        const im = bHtml.match(/(?:https?:)?\/\/im\.vsco\.co\/[^\s"'<>\\]+/i);
        if (im) direct = im[0].startsWith("http") ? im[0] : "https:" + im[0];
      }
    } catch (_) {}
  }

  if (!direct) {
    if (isCloudflare(resp)) {
      return {
        outcome: "needs_user",
        provider: "vsco",
        kind: "cloudflare",
        message: "VSCO requires Cloudflare clearance",
        details: { url: inputUrl, host: "vsco.co" },
      };
    }
    return {
      outcome: "fallback_to_python",
      provider: "vsco",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=vsco media_url_not_found",
    };
  }

  direct = direct.replace(/&amp;/g, "&");
  const extM = direct.split("?")[0].match(/\.([a-z0-9]{3,4})$/i);
  const ext = extM ? "." + extM[1].toLowerCase() : ".jpg";
  const filename = "vsco_" + mediaId + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: null,
      headers: {
        Referer: finalUrl,
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
      },
      accept_ranges: true,
      item_id: mediaId,
    }],
  };
}
