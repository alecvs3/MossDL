// Sandboxed QuickJS (rquickjs) Bunkr resolver (single files + albums + signed CDN).
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolveBunkrFileId(fileId, dlHost) {
  const apiUrl = "https://" + dlHost + "/api/_001_v2";
  const resp = http.post(apiUrl, {
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      Referer: "https://" + dlHost + "/file/" + fileId,
      Origin: "https://" + dlHost,
    },
    body: JSON.stringify({ id: String(fileId) }),
  });
  if (resp.status < 200 || resp.status >= 300) return null;
  let meta;
  try { meta = JSON.parse(resp.body || "{}"); } catch (_) { return null; }

  if (meta.mediafiles && meta.path) {
    const rawBase = String(meta.mediafiles).replace(/\/+$/, "");
    const rawPath = "/" + String(meta.path).replace(/^\/+/, "");
    let decodedPath = rawPath;
    try { decodedPath = decodeURIComponent(rawPath); } catch (_) {}
    const signUrl = "https://glb-apisign.cdn.cr/sign?path=" + encodeURIComponent(decodedPath);
    const sigResp = http.get(signUrl, { headers: { Accept: "application/json" } });
    if (sigResp.status >= 200 && sigResp.status < 300) {
      const sig = JSON.parse(sigResp.body || "{}");
      if (sig.token && sig.ex !== undefined && sig.ex !== null) {
        const encPath = decodedPath.split("/").map(encodeURIComponent).join("/");
        const qs = [];
        if (meta.original) qs.push("n=" + encodeURIComponent(String(meta.original)));
        qs.push("token=" + encodeURIComponent(String(sig.token)));
        qs.push("ex=" + encodeURIComponent(String(sig.ex)));
        return {
          direct: rawBase + encPath + "?" + qs.join("&"),
          original: meta.original ? String(meta.original) : null,
        };
      }
    }
  }

  if (meta.encrypted && meta.url && meta.timestamp) {
    const key = "SECRET_KEY_" + Math.floor(Number(meta.timestamp) / 3600);
    const raw = crypto.base64Decode(String(meta.url));
    let dec = "";
    for (let i = 0; i < raw.length; i++) {
      dec += String.fromCharCode(raw.charCodeAt(i) ^ key.charCodeAt(i % key.length));
    }
    return { direct: dec, original: null };
  }
  return null;
}

function resolveSingleFile(fileUrl, sourceUrl) {
  const resp = http.get(fileUrl);
  if (resp.status === 404 || resp.status === 410) return null;
  const text = resp.body || "";
  const finalUrl = resp.url || fileUrl;

  const dlLink = text.match(/https?:\/\/(dl\.bunkr\.[a-z0-9.-]+)\/file\/(\d+)/i);
  const fidAttr = text.match(/data-file-id=["'](\d+)["']/);
  if (dlLink || fidAttr) {
    const dlHost = dlLink ? dlLink[1] : "dl.bunkr.cr";
    const fileId = dlLink ? dlLink[2] : fidAttr[1];
    const resolved = resolveBunkrFileId(fileId, dlHost);
    if (resolved) {
      let fname = resolved.original;
      if (!fname) {
        const segs = resolved.direct.split("?")[0].split("/").filter(Boolean);
        fname = segs.length ? segs[segs.length - 1] : ("bunkr-" + fileId);
        try { fname = decodeURIComponent(fname); } catch (_) {}
      }
      return {
        source_url: sourceUrl,
        direct_url: resolved.direct,
        filename: fname,
        headers: { Referer: "https://" + dlHost + "/" },
        accept_ranges: true,
        item_id: String(fileId),
      };
    }
  }

  const dl = text.match(/href=["']([^"']+)["'][^>]*class=["'][^"']*ic-download-01[^"']*["']/) ||
             text.match(/class=["'][^"']*ic-download-01[^"']*["'][^>]*href=["']([^"']+)["']/);
  if (dl) {
    const direct = unescapeHtml(dl[1]);
    if (direct && direct !== "#") {
      const segs = direct.split("?")[0].split("/").filter(Boolean);
      return {
        source_url: sourceUrl,
        direct_url: url.resolve(finalUrl, direct),
        filename: segs.length ? segs[segs.length - 1] : "bunkr_file",
        accept_ranges: true,
      };
    }
  }

  const src = text.match(/<source[^>]+src=["']([^"']+)["']/i);
  if (src) {
    const direct = unescapeHtml(src[1]);
    const segs = direct.split("?")[0].split("/").filter(Boolean);
    return {
      source_url: sourceUrl,
      direct_url: url.resolve(finalUrl, direct),
      filename: segs.length ? segs[segs.length - 1] : "bunkr_file",
      accept_ranges: true,
    };
  }
  return null;
}

function resolve(inputUrl) {
  if (inputUrl.indexOf("/a/") !== -1) {
    const resp = http.get(inputUrl);
    if (resp.status === 404 || resp.status === 410) {
      return { outcome: "not_found", provider: "bunkr", message: "Bunkr album not found" };
    }
    if (resp.challenge) {
      return {
        outcome: "needs_captcha",
        provider: "bunkr",
        kind: resp.challenge.kind || "browser_session",
        page_url: resp.url || inputUrl,
        site_key: resp.challenge.site_key || null,
        reason: resp.challenge.reason || "challenge",
      };
    }
    const text = resp.body || "";
    const finalUrl = resp.url || inputUrl;

    const albumM = text.match(/window\.albumFiles\s*=\s*(\[[^\]]+\]);/);
    if (albumM) {
      try {
        const files = JSON.parse(albumM[1]);
        const items = [];
        for (let i = 0; i < files.length; i++) {
          const f = files[i];
          const furl = f.cdn || f.url;
          if (!furl) continue;
          items.push({
            source_url: inputUrl,
            direct_url: furl,
            filename: f.name || "file",
            size: typeof f.size === "number" ? f.size : null,
            accept_ranges: true,
            item_id: String(f.id || f.name || i),
          });
        }
        if (items.length) return { items: items };
      } catch (_) {}
    }

    const seen = {};
    const children = [];
    const rx = /href=["'](\/(?:v|f|d|i)\/[^"']+)["']/g;
    let m;
    while ((m = rx.exec(text)) !== null) {
      const rawPath = unescapeHtml(m[1]);
      const childUrl = url.resolve(finalUrl, rawPath);
      if (seen[childUrl]) continue;
      seen[childUrl] = true;
      children.push(childUrl);
    }

    const items = [];
    for (let i = 0; i < children.length; i++) {
      const item = resolveSingleFile(children[i], inputUrl);
      if (item) {
        items.push(item);
      } else {
        const segs = children[i].split("?")[0].split("/").filter(Boolean);
        let fname = segs.length ? segs[segs.length - 1] : "bunkr_file";
        try { fname = decodeURIComponent(fname); } catch (_) {}
        items.push({
          source_url: inputUrl,
          direct_url: children[i],
          filename: fname,
          accept_ranges: true,
        });
      }
    }
    if (items.length) return { items: items };
    return {
      outcome: "fallback_to_python",
      provider: "bunkr",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=bunkr empty_album",
    };
  }

  const single = resolveSingleFile(inputUrl, inputUrl);
  if (single) return { items: [single] };
  return {
    outcome: "fallback_to_python",
    provider: "bunkr",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=bunkr download_link_not_found",
  };
}
