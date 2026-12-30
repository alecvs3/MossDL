// Sandboxed QuickJS (rquickjs) Iceyfile (YetiShare) resolver.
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
  let fname = data.page_title || (segs.length ? segs[segs.length - 1] : ("file-" + fileId));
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
    return { outcome: "not_found", provider: "iceyfile", message: "Iceyfile file not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "iceyfile",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  const originM = finalUrl.match(/^(https?:\/\/[^/]+)/i);
  const origin = originM ? originM[1] : "https://iceyfile.com";
  const sc = (resp.headers && resp.headers["set-cookie"]) || "";
  const cookieHdr = sc ? sc.split(";")[0].trim() : "";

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
    provider: "iceyfile",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=iceyfile download_link_not_found",
  };
}
