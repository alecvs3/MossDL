// Sandboxed QuickJS (rquickjs) Rootz (rootz.so) resolver.
function resolve(inputUrl) {
  const site = "https://www.rootz.so";
  const segs = inputUrl.split("?")[0].split("#")[0].split("/").filter(Boolean);
  const fileId = segs.length ? segs[segs.length - 1] : "";
  if (!fileId) {
    return {
      outcome: "fallback_to_python",
      provider: "rootz",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rootz missing_file_id",
    };
  }

  let data = {};
  let extraHeaders = {};

  if (fileId.indexOf("-") !== -1) {
    const resp = http.get(site + "/api/files/download/" + fileId, {
      headers: { Accept: "application/json" },
    });
    if (resp.status === 404 || resp.status === 410) {
      return { outcome: "not_found", provider: "rootz", message: "Rootz file not found" };
    }
    if (resp.status === 429) {
      return { outcome: "rate_limited", provider: "rootz", message: "Rootz rate limited" };
    }
    const parsed = JSON.parse(resp.body || "{}");
    data = parsed.data || {};
  } else {
    const pageUrl = site + "/d/" + fileId;
    const page = http.get(pageUrl);
    if (page.status === 404 || page.status === 410) {
      return { outcome: "not_found", provider: "rootz", message: "Rootz file not found" };
    }
    const tm = (page.body || "").match(/pageToken\\?"\s*:\s*\\?"([^"\\]+)/);
    if (!tm) {
      return {
        outcome: "fallback_to_python",
        provider: "rootz",
        reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rootz missing_page_token",
      };
    }
    extraHeaders = { "X-Page-Token": tm[1], Referer: pageUrl };
    const resp = http.get(site + "/api/files/download-by-short?shortId=" + encodeURIComponent(fileId), {
      headers: { Accept: "application/json", "X-Page-Token": tm[1], Referer: pageUrl },
    });
    if (resp.status === 429) {
      return { outcome: "rate_limited", provider: "rootz", message: "Rootz asks for a pause between downloads" };
    }
    if (resp.status !== 200) {
      return {
        outcome: "fallback_to_python",
        provider: "rootz",
        reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rootz short_api_http_" + resp.status,
      };
    }
    const parsed = JSON.parse(resp.body || "{}");
    data = parsed.data || {};
  }

  if (data.status === "deleted") {
    return { outcome: "not_found", provider: "rootz", message: "Rootz file not found or deleted" };
  }
  if (!data.url && data.fileId) {
    if (data.passwordProtected) {
      return {
        outcome: "needs_user",
        provider: "rootz",
        kind: "browser_handoff",
        message: "This Rootz file needs a password",
        details: { url: inputUrl, reason: "password" },
      };
    }
    if (Number(data.cooldownRemaining || 0) > 0) {
      return {
        outcome: "rate_limited",
        provider: "rootz",
        retry_after_secs: Math.ceil(Number(data.cooldownRemaining)),
        message: "Rootz cooldown active",
      };
    }
    const pr = http.get(site + "/api/files/proxy-download/" + data.fileId, { headers: extraHeaders, allow_redirects: false });
    if (pr.status === 429) {
      return { outcome: "rate_limited", provider: "rootz", message: "Rootz asks for a pause between downloads" };
    }
    const loc = pr.headers && pr.headers["location"];
    if (loc && loc.indexOf("rootz.so") === -1) {
      data.url = loc;
    }
  }

  if (!data.url) {
    return {
      outcome: "fallback_to_python",
      provider: "rootz",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=rootz download_link_not_found",
    };
  }
  const fname = data.filename || data.fileName || ("rootz-" + fileId);
  const size = typeof data.size === "number" ? data.size : null;
  return {
    items: [{
      source_url: inputUrl,
      direct_url: data.url,
      filename: fname,
      size: size,
      accept_ranges: true,
      item_id: fileId,
    }],
  };
}
