// Sandboxed QuickJS (rquickjs) pCloud resolver.
function extractCode(u) {
  const m = u.match(/[?&]code=([^&#]+)/i);
  if (m) return decodeURIComponent(m[1]).trim();
  const parts = u.split("#")[0].split("?")[0].split("/").filter(Boolean);
  return parts.length ? parts[parts.length - 1] : "";
}

function checkApiError(data) {
  const res = data.result;
  if (res === undefined || res === null || res === 0) return null;
  const msg = String(data.error || ("pCloud API error " + res));
  const low = msg.toLowerCase();
  if ([7001, 7002, 7003, 7004, 2009, 2010].indexOf(res) !== -1 ||
      low.indexOf("invalid link") !== -1 || low.indexOf("deleted") !== -1 ||
      low.indexOf("not found") !== -1 || low.indexOf("expired") !== -1) {
    return { outcome: "not_found", provider: "pcloud", message: "pCloud: " + msg };
  }
  if ([7005, 7006].indexOf(res) !== -1 || low.indexOf("traffic") !== -1 || low.indexOf("quota") !== -1) {
    return { outcome: "rate_limited", provider: "pcloud", message: "pCloud: " + msg };
  }
  if (low.indexOf("password") !== -1) {
    return { outcome: "needs_user", provider: "pcloud", kind: "password", message: "pCloud: " + msg, details: {} };
  }
  return {
    outcome: "fallback_to_python",
    provider: "pcloud",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=pcloud api_error_" + res,
  };
}

function getDownloadUrl(code, fileid, showData) {
  if (showData && Array.isArray(showData.hosts) && showData.hosts.length && showData.path) {
    return { url: "https://" + showData.hosts[0] + showData.path };
  }
  let apiUrl = "https://api.pcloud.com/getpublinkdownload?code=" + encodeURIComponent(code);
  if (fileid !== undefined && fileid !== null) {
    apiUrl += "&fileid=" + encodeURIComponent(String(fileid));
  }
  const resp = http.get(apiUrl, { headers: { Accept: "application/json" } });
  if (resp.status < 200 || resp.status >= 300) return { error: "http_" + resp.status };
  const dl = JSON.parse(resp.body || "{}");
  const err = checkApiError(dl);
  if (err) return { outcome: err };
  if (Array.isArray(dl.hosts) && dl.hosts.length && dl.path) {
    return { url: "https://" + dl.hosts[0] + dl.path };
  }
  return { error: "missing_hosts_or_path" };
}

function resolve(inputUrl) {
  const code = extractCode(inputUrl);
  if (!code) {
    return {
      outcome: "fallback_to_python",
      provider: "pcloud",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=pcloud missing_code",
    };
  }
  const resp = http.get("https://api.pcloud.com/showpublink?code=" + encodeURIComponent(code), {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "pcloud", message: "pCloud link not found" };
  }
  const data = JSON.parse(resp.body || "{}");
  const err = checkApiError(data);
  if (err) return err;

  const meta = data.metadata || {};
  if (!meta.name && !meta.isfolder) {
    return {
      outcome: "fallback_to_python",
      provider: "pcloud",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=pcloud missing_metadata",
    };
  }

  if (meta.isfolder) {
    const items = [];
    function walk(node, prefix) {
      const name = node.name || "item";
      const rel = prefix ? prefix + "/" + name : name;
      if (node.isfolder) {
        const children = node.contents || [];
        for (let i = 0; i < children.length; i++) walk(children[i], rel);
      } else {
        const fid = node.fileid;
        const dl = getDownloadUrl(code, fid, null);
        if (dl.url) {
          items.push({
            source_url: inputUrl,
            direct_url: dl.url,
            filename: name,
            size: typeof node.size === "number" ? node.size : null,
            accept_ranges: true,
            item_id: fid != null ? String(fid) : rel,
            relative_path: rel,
          });
        }
      }
    }
    walk(meta, "");
    if (items.length) return { items: items };
    return { outcome: "not_found", provider: "pcloud", message: "pCloud folder has no files" };
  }

  const dl = getDownloadUrl(code, null, data);
  if (dl.outcome) return dl.outcome;
  if (!dl.url) {
    return {
      outcome: "fallback_to_python",
      provider: "pcloud",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=pcloud " + (dl.error || "download_failed"),
    };
  }
  return {
    items: [{
      source_url: inputUrl,
      direct_url: dl.url,
      filename: meta.name || code,
      size: typeof meta.size === "number" ? meta.size : null,
      accept_ranges: true,
      item_id: code,
    }],
  };
}
