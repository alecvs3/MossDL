// Sandboxed QuickJS (rquickjs) MediaFire resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function extractDirect(text, finalUrl) {
  const scram = text.match(/data-scrambled-url\s*=\s*["']([^"']+)["']/i);
  if (scram) {
    const decoded = crypto.base64Decode(scram[1]).trim();
    if (decoded.indexOf("http") === 0) return decoded;
  }
  const btn = text.match(/<a[^>]+id\s*=\s*["']downloadButton["'][^>]+href\s*=\s*["']([^"']+)["']/i) ||
              text.match(/<a[^>]+href\s*=\s*["']([^"']+)["'][^>]+id\s*=\s*["']downloadButton["']/i);
  if (btn) {
    const raw = btn[1].trim();
    if (raw.indexOf("javascript:") !== 0 && raw.indexOf("#") !== 0) {
      return url.resolve(finalUrl, unescapeHtml(raw));
    }
  }
  const rx = text.match(/(?:download_link|downloadlink|download)\s*[:=]\s*["']([^"']+)["']/i);
  if (rx) {
    const cand = url.resolve(finalUrl, unescapeHtml(rx[1]));
    if (cand.indexOf("mediafireusercontent") !== -1 || cand.indexOf("/download") !== -1) return cand;
  }
  const links = html.select(text, "a[href]");
  for (let i = 0; i < links.length; i++) {
    const href = links[i].attrs && links[i].attrs.href;
    if (!href) continue;
    const abs = url.resolve(finalUrl, href);
    const low = abs.toLowerCase();
    if (low.indexOf("mediafireusercontent") !== -1 || low.indexOf("/download") !== -1) {
      return abs;
    }
  }
  return null;
}

function resolve(inputUrl) {
  const hostM = inputUrl.match(/^https?:\/\/([^/]+)/i);
  const host = hostM ? hostM[1].toLowerCase() : "";
  if (/^download\d+\.mediafire\.com$/.test(host) || host.indexOf("mediafireusercontent.com") !== -1) {
    const segs = inputUrl.split("?")[0].split("/").filter(Boolean);
    let fname = segs.length ? segs[segs.length - 1] : "download";
    try { fname = decodeURIComponent(fname).replace(/\+/g, " ").trim(); } catch (_) {}
    return {
      items: [{
        source_url: inputUrl,
        direct_url: inputUrl,
        filename: fname || "download",
        accept_ranges: true,
      }],
    };
  }

  const folderM = inputUrl.match(/\/folder\/([A-Za-z0-9]+)/i);
  if (folderM) {
    const fkey = folderM[1];
    const items = [];
    const visited = {};
    function walk(key, prefix) {
      if (visited[key]) return;
      visited[key] = true;
      let chunk = 1;
      while (chunk <= 20) {
        const apiUrl = "https://www.mediafire.com/api/1.4/folder/get_content.php?folder_key=" +
          encodeURIComponent(key) + "&content_type=files&chunk=" + chunk + "&chunk_size=1000&filter=public&response_format=json";
        const r = http.get(apiUrl, { headers: { Accept: "application/json" } });
        if (r.status !== 200) break;
        const data = JSON.parse(r.body || "{}");
        const content = (data.response && data.response.folder_content) || {};
        const files = content.files || [];
        for (let i = 0; i < files.length; i++) {
          const f = files[i];
          const qk = f.quickkey;
          const fn = f.filename || qk || "file";
          const rel = prefix ? prefix + "/" + fn : fn;
          const sz = f.size != null && /^\d+$/.test(String(f.size)) ? parseInt(String(f.size), 10) : null;
          items.push({
            source_url: inputUrl,
            direct_url: "https://www.mediafire.com/file/" + qk,
            filename: fn,
            size: sz,
            accept_ranges: true,
            item_id: qk,
            relative_path: rel,
          });
        }
        if (content.more_chunks !== "yes" || !files.length) break;
        chunk++;
      }
    }
    walk(fkey, "");
    if (items.length) return { items: items };
  }

  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "mediafire", message: "MediaFire file not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "mediafire", message: "MediaFire rate limited" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "mediafire",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const finalUrl = resp.url || inputUrl;
  const direct = extractDirect(resp.body || "", finalUrl);
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "mediafire",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=mediafire download_link_not_found",
    };
  }
  const segs = direct.split("?")[0].split("/").filter(Boolean);
  let fname = segs.length ? segs[segs.length - 1] : "download";
  try { fname = decodeURIComponent(fname).replace(/\+/g, " ").trim(); } catch (_) {}
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname || "download",
      accept_ranges: true,
    }],
  };
}
