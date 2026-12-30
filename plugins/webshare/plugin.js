// Sandboxed QuickJS (rquickjs) Webshare.cz resolver.
function xmlTag(xml, tag) {
  const rx = new RegExp("<" + tag + "[^>]*>([\\s\\S]*?)</" + tag + ">", "i");
  const m = String(xml || "").match(rx);
  if (!m) return "";
  return m[1]
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .trim();
}

function parseWebshareUrl(u) {
  const m = String(u || "").match(/\/(file|folder)\/([A-Za-z0-9]+)/i);
  return m ? { kind: m[1].toLowerCase(), ident: m[2] } : null;
}

function resolve(inputUrl) {
  const parsed = parseWebshareUrl(inputUrl);
  if (!parsed || parsed.kind !== "file") {
    return {
      outcome: "fallback_to_python",
      provider: "webshare",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=webshare unsupported_or_folder_url",
    };
  }
  const ident = parsed.ident;
  const headers = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    Accept: "text/xml; charset=UTF-8",
  };

  const infoResp = http.post("https://webshare.cz/api/file_info/", {
    headers: headers,
    body: "ident=" + encodeURIComponent(ident),
  });
  if (infoResp.status === 404 || infoResp.status === 410) {
    return { outcome: "not_found", provider: "webshare", message: "Webshare file not found" };
  }
  const infoXml = infoResp.body || "";
  if (xmlTag(infoXml, "status").toUpperCase() !== "OK") {
    const msg = xmlTag(infoXml, "message") || "Webshare file_info failed";
    if (/not found|removed/i.test(msg)) {
      return { outcome: "not_found", provider: "webshare", message: msg };
    }
    return {
      outcome: "fallback_to_python",
      provider: "webshare",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=webshare file_info_error=" + msg,
    };
  }
  if (xmlTag(infoXml, "removed") === "1" || xmlTag(infoXml, "available") === "0") {
    return { outcome: "not_found", provider: "webshare", message: "Webshare file removed or unavailable" };
  }
  if (xmlTag(infoXml, "password") === "1") {
    return {
      outcome: "needs_user",
      provider: "webshare",
      kind: "password",
      message: "Webshare file requires a password",
      details: { ident: ident },
    };
  }

  const name = xmlTag(infoXml, "name") || ident;
  const sizeStr = xmlTag(infoXml, "size");
  const size = /^\d+$/.test(sizeStr) ? parseInt(sizeStr, 10) : null;

  const linkResp = http.post("https://webshare.cz/api/file_link/", {
    headers: headers,
    body: "ident=" + encodeURIComponent(ident) + "&download_type=file_download",
  });
  const linkXml = linkResp.body || "";
  const direct = xmlTag(linkXml, "link");
  if (xmlTag(linkXml, "status").toUpperCase() !== "OK" || !direct) {
    const msg = xmlTag(linkXml, "message") || "Webshare file_link failed";
    return {
      outcome: "fallback_to_python",
      provider: "webshare",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=webshare file_link_error=" + msg,
    };
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: name,
      size: size,
      accept_ranges: true,
      item_id: ident,
    }],
  };
}
