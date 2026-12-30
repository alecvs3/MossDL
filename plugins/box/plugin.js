// Sandboxed QuickJS (rquickjs) Box resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "box", message: "Box share not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "box", message: "Box rate limited" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "box",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const dl = text.match(/href=["']([^"']*\/shared\/static\/[^"']+)["']/i);
  if (dl) {
    const direct = url.resolve(finalUrl, unescapeHtml(dl[1]));
    const parts = direct.split("?")[0].split("/").filter(Boolean);
    const fname = parts.length ? decodeURIComponent(parts[parts.length - 1]) : "box_file";
    return {
      items: [{
        source_url: inputUrl,
        direct_url: direct,
        filename: fname,
        accept_ranges: true,
      }],
    };
  }

  const psdMatch = text.match(/Box\.postStreamData\s*=\s*(\{[\s\S]*?\});/);
  if (psdMatch) {
    try {
      const psd = JSON.parse(psdMatch[1]);
      const sharedItem = psd["/app-api/enduserapp/shared-item"] || {};
      const sharedName = sharedItem.sharedName;
      const itemId = sharedItem.itemID;
      const itemType = sharedItem.itemType || "file";
      if (sharedName && itemId && itemType === "file") {
        const itemBlob = psd["/app-api/enduserapp/item/f_" + itemId] || {};
        const metaItems = itemBlob.items || [];
        const meta = metaItems.length > 0 && typeof metaItems[0] === "object" ? metaItems[0] : {};
        const fname = meta.name || ("box_" + itemId);
        const size = typeof meta.itemSize === "number" ? meta.itemSize : null;
        const originM = finalUrl.match(/^(https?:\/\/[^/]+)/i);
        const host = originM ? originM[1] : "https://app.box.com";
        const direct = host + "/index.php?rm=box_download_shared_file&shared_name=" +
          encodeURIComponent(String(sharedName)) + "&file_id=f_" + itemId;
        return {
          items: [{
            source_url: inputUrl,
            direct_url: direct,
            filename: fname,
            size: size,
            headers: { Referer: finalUrl },
            accept_ranges: true,
            item_id: "f_" + itemId,
          }],
        };
      }
    } catch (_) {}
  }

  return {
    outcome: "fallback_to_python",
    provider: "box",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=box direct_link_not_found",
  };
}
