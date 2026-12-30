// Sandboxed QuickJS (rquickjs) Rumble video resolver.
function sanitize(s) {
  return String(s || "rumble_video").replace(/[<>:"/\\|?*]+/g, "_").trim();
}

function isCloudflare(resp) {
  if (!resp) return false;
  const hdrs = resp.headers || {};
  if (String(hdrs["cf-mitigated"] || "").toLowerCase() === "challenge") return true;
  if (resp.status === 403 || resp.status === 503) {
    const low = String(resp.body || "").slice(0, 8192).toLowerCase();
    if (
      low.indexOf("just a moment") >= 0 ||
      low.indexOf("__cf_chl_") >= 0 ||
      low.indexOf("challenges.cloudflare.com") >= 0 ||
      low.indexOf("attention required") >= 0
    ) {
      return true;
    }
  }
  return false;
}

function tryParseJson(resp) {
  if (!resp || resp.status < 200 || resp.status >= 300) return null;
  const trimmed = String(resp.body || "").trim();
  if (!trimmed || trimmed[0] !== "{") return null;
  try {
    return JSON.parse(trimmed);
  } catch (_) {
    return null;
  }
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "rumble", message: "Rumble video not found" };
  }
  if (isCloudflare(resp)) {
    return {
      outcome: "needs_user",
      provider: "rumble",
      kind: "cloudflare",
      message: "Rumble page requires Cloudflare clearance",
      details: { url: inputUrl, host: "rumble.com" },
    };
  }
  const body = resp.body || "";

  const embedM = body.match(/rumble\.com\/embed\/([a-z0-9]+)/i);
  if (!embedM) {
    return {
      outcome: "fallback_to_python",
      provider: "rumble",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rumble embed_id_not_found",
    };
  }
  const embedId = embedM[1];
  const apiUrlV2 = "https://rumble.com/embedJS/u3?request=video&ver=2&v=" + encodeURIComponent(embedId);
  let apiResp = http.get(apiUrlV2, { headers: { Accept: "application/json", Referer: inputUrl } });
  let data = tryParseJson(apiResp);

  // Retry once on intermittent Cloudflare 403/HTML response using browser embed Referer
  if (!data && isCloudflare(apiResp)) {
    const embedReferer = "https://rumble.com/embed/" + encodeURIComponent(embedId) + "/";
    const retryUrls = [
      apiUrlV2,
      "https://rumble.com/embedJS/u3?request=video&v=" + encodeURIComponent(embedId),
    ];
    for (let i = 0; i < retryUrls.length && !data; i++) {
      apiResp = http.get(retryUrls[i], { headers: { Accept: "*/*", Referer: embedReferer } });
      data = tryParseJson(apiResp);
    }
  }

  if (!data && isCloudflare(apiResp) && browser.available()) {
    try {
      const solved = browser.solve(apiUrlV2, {
        wait_ms: 2000,
        timeout_ms: 20000,
        extra_headers: { Referer: "https://rumble.com/embed/" + encodeURIComponent(embedId) + "/" },
      });
      const txt = String(solved.html || "").replace(/^[\s\S]*?<pre[^>]*>/i, "").replace(/<\/pre>[\s\S]*$/i, "").trim();
      if (txt.startsWith("{")) {
        data = JSON.parse(txt);
      } else {
        const retry = http.get(apiUrlV2, { headers: { Accept: "application/json", Referer: inputUrl } });
        data = tryParseJson(retry);
      }
    } catch (_) {}
  }

  if (!data) {
    if (isCloudflare(apiResp)) {
      return {
        outcome: "needs_user",
        provider: "rumble",
        kind: "cloudflare",
        message: "Rumble embed API requires Cloudflare clearance",
        details: { url: inputUrl, host: "rumble.com" },
      };
    }
    return {
      outcome: "fallback_to_python",
      provider: "rumble",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rumble embed_api_http_" + (apiResp ? apiResp.status : 0),
    };
  }

  let direct = null;
  let size = null;
  let ext = ".mp4";

  // Prefer highest-resolution mp4 from `ua.mp4` (ver=2 schema)
  if (data.ua && data.ua.mp4) {
    const heights = Object.keys(data.ua.mp4)
      .map((k) => parseInt(k, 10))
      .filter((n) => !isNaN(n))
      .sort((a, b) => b - a);
    for (let i = 0; i < heights.length; i++) {
      const entry = data.ua.mp4[String(heights[i])];
      if (entry && entry.url) {
        direct = entry.url;
        if (entry.meta && typeof entry.meta.size === "number") size = entry.meta.size;
        break;
      }
    }
  }
  // Fallback: v1 `ua[height] = [url, ...]`
  if (!direct && data.ua && typeof data.ua === "object") {
    const heights = Object.keys(data.ua)
      .map((k) => parseInt(k, 10))
      .filter((n) => !isNaN(n))
      .sort((a, b) => b - a);
    for (let i = 0; i < heights.length; i++) {
      const entry = data.ua[String(heights[i])];
      if (Array.isArray(entry) && typeof entry[0] === "string") {
        direct = entry[0];
        break;
      }
    }
  }
  if (!direct && typeof data.u === "string") {
    direct = data.u;
  }
  if (!direct && data.u && data.u.mp4 && data.u.mp4.url) {
    direct = data.u.mp4.url;
    if (data.u.mp4.meta && typeof data.u.mp4.meta.size === "number") size = data.u.mp4.meta.size;
  }
  if (!direct && data.u && data.u.webm && data.u.webm.url) {
    direct = data.u.webm.url;
    ext = ".webm";
  }
  if (!direct && data.u && data.u.hls && data.u.hls.url) {
    direct = data.u.hls.url;
    ext = ".m3u8";
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "rumble",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rumble stream_url_not_found",
    };
  }

  const base = sanitize(data.title || embedId);
  const filename = /\.(mp4|webm|m3u8)$/i.test(base) ? base : base + ext;

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: filename,
      size: size,
      headers: { Referer: "https://rumble.com/" },
      accept_ranges: ext !== ".m3u8",
      item_id: embedId,
    }],
  };
}
