// Sandboxed QuickJS (rquickjs) VOE (voe.sx) resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function decodeVoePayload(raw) {
  try {
    let s = crypto.rot13(String(raw || ""));
    const toks = ["@$", "^^", "~@", "%?", "*~", "!!", "#&"];
    for (let i = 0; i < toks.length; i++) {
      s = s.split(toks[i]).join("");
    }
    s = crypto.base64Decode(s);
    let shifted = "";
    for (let i = 0; i < s.length; i++) {
      shifted += String.fromCharCode(s.charCodeAt(i) - 3);
    }
    const rev = shifted.split("").reverse().join("");
    const decoded = crypto.base64Decode(rev);
    const val = JSON.parse(decoded);
    return (val && typeof val === "object") ? val : null;
  } catch (_) {
    return null;
  }
}

function resolve(inputUrl) {
  let resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "voe", message: "VOE video not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "voe",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  let text = resp.body || "";
  let finalUrl = resp.url || inputUrl;

  const redir = text.match(/window\.location\.href\s*=\s*['"](https?:\/\/[^'"]+)['"]/);
  if (redir && text.indexOf("application/json") === -1 && text.indexOf('"hls"') === -1 && text.indexOf("'hls'") === -1) {
    resp = http.get(redir[1], { headers: { Referer: finalUrl } });
    text = resp.body || "";
    finalUrl = resp.url || redir[1];
  }

  const rx = /<script[^>]*type=["']application\/json["'][^>]*>([\s\S]*?)<\/script>/gi;
  let jm;
  while ((jm = rx.exec(text)) !== null) {
    let arr;
    try { arr = JSON.parse(jm[1].trim()); } catch (_) { continue; }
    if (Array.isArray(arr) && arr.length > 0 && typeof arr[0] === "string") {
      const data = decodeVoePayload(arr[0]);
      if (data) {
        const direct = data.direct_access_url || data.source;
        if (typeof direct === "string" && direct.indexOf("http") === 0) {
          const title = String(data.title || "").trim().replace(/[<>:"/\\|?*]+/g, "_");
          const ext = direct.indexOf(".m3u8") !== -1 ? ".m3u8" : ".mp4";
          const segs = finalUrl.split("?")[0].split("/").filter(Boolean);
          const leaf = segs.length ? segs[segs.length - 1] : "video";
          const fname = title
            ? (title.toLowerCase().slice(-ext.length) === ext ? title : (title + ext))
            : (leaf + ext);
          return {
            items: [{
              source_url: inputUrl,
              direct_url: direct,
              filename: fname,
              headers: { Referer: finalUrl },
              accept_ranges: true,
            }],
          };
        }
      }
    }
  }

  const m = text.match(/["']hls["']\s*:\s*["']([^"']+)["']/) ||
            text.match(/["']mp4["']\s*:\s*["']([^"']+)["']/);
  if (m) {
    const direct = unescapeHtml(m[1]);
    const segs = finalUrl.split("?")[0].split("/").filter(Boolean);
    const fname = segs.length ? segs[segs.length - 1] : "video.mp4";
    return {
      items: [{
        source_url: inputUrl,
        direct_url: direct,
        filename: fname,
        accept_ranges: true,
      }],
    };
  }

  return {
    outcome: "fallback_to_python",
    provider: "voe",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=voe media_not_found",
  };
}
