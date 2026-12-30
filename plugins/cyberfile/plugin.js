// Sandboxed QuickJS (rquickjs) Cyberfile (YetiShare) resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolveFileId(inputUrl, origin, fileId, referer, cookieHdr) {
  const hdrs = {
    "Content-Type": "application/x-www-form-urlencoded",
    "X-Requested-With": "XMLHttpRequest",
    Referer: referer,
    Accept: "application/json",
  };
  if (cookieHdr) hdrs.Cookie = cookieHdr;
  const resp = http.post(origin + "/account/ajax/file_details", {
    headers: hdrs,
    body: "u=" + encodeURIComponent(String(fileId)),
  });
  if (resp.status < 200 || resp.status >= 300) return null;
  let data;
  try { data = JSON.parse(resp.body || "{}"); } catch (_) { return null; }
  const detailsHtml = String(data.html || "");
  const m = detailsHtml.match(/openUrl\(\s*['"](https?:\/\/[^'"]+download_token=[^'"]+)['"]/i) ||
            detailsHtml.match(/(https?:\/\/[^"'\s<>\\]+download_token=[^"'\s<>\\]+)/i);
  if (!m) return null;
  const direct = unescapeHtml(m[1]).replace(/\\\//g, "/");
  const segs = direct.split("?")[0].split("/").filter(Boolean);
  let fname = segs.length ? segs[segs.length - 1] : ("file-" + fileId);
  try { fname = decodeURIComponent(fname); } catch (_) {}
  return {
    source_url: inputUrl,
    direct_url: direct,
    filename: fname,
    headers: { Referer: referer },
    accept_ranges: true,
    item_id: String(fileId),
  };
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "cyberfile", message: "Cyberfile file not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "cyberfile",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const originM = finalUrl.match(/^(https?:\/\/[^/]+)/i);
  const origin = originM ? originM[1] : "https://cyberfile.me";
  const sc = (resp.headers && resp.headers["set-cookie"]) || "";
  const cookieHdr = sc ? sc.split(";")[0].trim() : "";

  const folderM = text.match(/loadImages\(\s*['"]folder['"]\s*,\s*['"]?(\d+)['"]?/);
  if (folderM) {
    const hdrs = {
      "Content-Type": "application/x-www-form-urlencoded",
      "X-Requested-With": "XMLHttpRequest",
      Referer: finalUrl,
      Accept: "application/json",
    };
    if (cookieHdr) hdrs.Cookie = cookieHdr;
    const fr = http.post(origin + "/account/ajax/load_files", {
      headers: hdrs,
      body: "pageType=folder&nodeId=" + encodeURIComponent(folderM[1]) + "&pageStart=1&perPage=0&filterOrderBy=",
    });
    if (fr.status >= 200 && fr.status < 300) {
      const fd = JSON.parse(fr.body || "{}");
      const fhtml = String(fd.html || "");
      const seen = {};
      const items = [];
      const rx = /(?:fileId=["']?(\d+)["']?|showFileInformation\((\d+)\))/gi;
      let m;
      while ((m = rx.exec(fhtml)) !== null) {
        const fid = m[1] || m[2];
        if (seen[fid]) continue;
        seen[fid] = true;
        const item = resolveFileId(inputUrl, origin, fid, finalUrl, cookieHdr);
        if (item) items.push(item);
      }
      if (items.length) return { items: items };
      if (fhtml.indexOf("no-results-wrapper") !== -1 || fhtml.indexOf("No files found within this folder") !== -1) {
        return { outcome: "not_found", provider: "cyberfile", message: "Cyberfile folder is empty" };
      }
    }
  }

  const fidM = text.match(/showFileInformation\((\d+)\)/);
  if (fidM) {
    const item = resolveFileId(inputUrl, origin, fidM[1], finalUrl, cookieHdr);
    if (item) return { items: [item] };
  }

  const dm = text.match(/href=["']([^"']*download_token=[^"']*)["']/i);
  if (dm) {
    const direct = url.resolve(finalUrl, unescapeHtml(dm[1]));
    const segs = direct.split("?")[0].split("/").filter(Boolean);
    const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "download";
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
    provider: "cyberfile",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=cyberfile download_link_not_found",
  };
}
