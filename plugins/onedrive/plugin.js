// Sandboxed QuickJS (rquickjs) OneDrive / 1drv.ms share resolver.
const BADGER_TOKEN_URL = "https://api-badgerp.svc.ms/v1.0/token";
const BADGER_APP_ID = "5cbed6ac-a083-4e14-b191-b4ba07653de2";
const SPO_PERSONAL_SHARES_BASE = "https://my.microsoftpersonalcontent.com/_api/v2.0/shares";

function encodeShareToken(shareUrl) {
  const b64 = crypto.base64Encode(shareUrl);
  return "u!" + b64.replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
}

function getQueryParam(rawUrl, key) {
  const qIdx = String(rawUrl || "").indexOf("?");
  if (qIdx === -1) return "";
  const query = rawUrl.slice(qIdx + 1).split("#")[0];
  const parts = query.split("&");
  const lowKey = key.toLowerCase();
  for (let i = 0; i < parts.length; i++) {
    const eq = parts[i].indexOf("=");
    if (eq === -1) continue;
    const k = parts[i].slice(0, eq).toLowerCase();
    if (k === lowKey) {
      try { return decodeURIComponent(parts[i].slice(eq + 1).replace(/\+/g, " ")); } catch (_) {
        return parts[i].slice(eq + 1);
      }
    }
  }
  return "";
}

function isMigratedPersonalSpo(canonicalUrl) {
  const migrated = getQueryParam(canonicalUrl, "migratedtospo").trim().toLowerCase();
  const redeem = getQueryParam(canonicalUrl, "redeem").trim();
  return migrated === "true" || migrated === "1" || redeem.length > 0;
}

function collectItems(inputUrl, rootData, spoCtx) {
  const items = [];
  function collect(node, prefix, depth) {
    if (!node || depth > 16) return;
    const dl = node["@microsoft.graph.downloadUrl"] || node["@content.downloadUrl"];
    if (dl) {
      items.push({
        source_url: inputUrl,
        direct_url: dl,
        filename: node.name || "onedrive_file.bin",
        size: typeof node.size === "number" ? node.size : null,
        accept_ranges: true,
        item_id: node.id ? String(node.id) : null,
        relative_path: prefix ? (prefix + "/" + (node.name || "")) : null,
      });
      return;
    }
    let children = Array.isArray(node.children) ? node.children : null;
    if (!children && node.folder && node.id && spoCtx) {
      const childUrl =
        spoCtx.apiBase +
        "/" +
        spoCtx.shareToken +
        "/items/" +
        encodeURIComponent(String(node.id)) +
        "/children";
      const cResp = http.get(childUrl, { headers: spoCtx.headers });
      if (cResp.status >= 200 && cResp.status < 300) {
        try {
          const parsed = JSON.parse(cResp.body || "{}");
          children = Array.isArray(parsed.value) ? parsed.value : [];
        } catch (_) {}
      }
    }
    if (Array.isArray(children)) {
      const nextPrefix = prefix ? (prefix + "/" + (node.name || "")) : (node.name || "");
      for (let i = 0; i < children.length; i++) {
        collect(children[i], nextPrefix, depth + 1);
      }
    }
  }
  collect(rootData, "", 0);
  return items;
}

function resolvePersonalSpo(inputUrl, canonicalUrl) {
  const tokResp = http.post(BADGER_TOKEN_URL, {
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ appId: BADGER_APP_ID }),
  });
  let badgerToken = "";
  try {
    const parsed = JSON.parse(tokResp.body || "{}");
    badgerToken = String(parsed.token || "").trim();
  } catch (_) {}
  if (!badgerToken) {
    return {
      outcome: "fallback_to_python",
      provider: "onedrive",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=onedrive badger_token_missing",
    };
  }

  const redeem = getQueryParam(canonicalUrl, "redeem").trim();
  let shareToken;
  if (redeem) {
    shareToken = "u!" + redeem.replace(/=+$/, "");
  } else if (/1drv\.ms\//i.test(inputUrl)) {
    shareToken = encodeShareToken(inputUrl);
  } else {
    shareToken = encodeShareToken(canonicalUrl);
  }

  const spoHeaders = {
    Authorization: "Badger " + badgerToken,
    Prefer: "autoredeem",
    Accept: "application/json",
  };
  const apiUrl = SPO_PERSONAL_SHARES_BASE + "/" + shareToken + "/driveItem";
  const resp = http.get(apiUrl, { headers: spoHeaders });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "onedrive", message: "OneDrive item not found" };
  }
  let data = null;
  try {
    data = JSON.parse(resp.body || "{}");
  } catch (_) {
    return {
      outcome: "fallback_to_python",
      provider: "onedrive",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=onedrive spo_invalid_json",
    };
  }

  const items = collectItems(inputUrl, data, {
    apiBase: SPO_PERSONAL_SHARES_BASE,
    shareToken: shareToken,
    headers: spoHeaders,
  });
  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "onedrive",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=onedrive no_downloadable_items",
    };
  }
  return { items: items };
}

function resolve(inputUrl) {
  let shareUrl = inputUrl;
  if (/1drv\.ms\//i.test(inputUrl)) {
    const redir = http.get(inputUrl);
    if (redir.status === 404 || redir.status === 410) {
      return { outcome: "not_found", provider: "onedrive", message: "OneDrive link not found" };
    }
    if (redir.url) shareUrl = redir.url;
  }

  if (isMigratedPersonalSpo(shareUrl)) {
    return resolvePersonalSpo(inputUrl, shareUrl);
  }

  const token = encodeShareToken(shareUrl);
  const apiUrl =
    "https://api.onedrive.com/v1.0/shares/" +
    token +
    "/driveItem?$expand=children";

  const resp = http.get(apiUrl, {
    headers: { Accept: "application/json", Prefer: "redeemSharingLinkIfNecessary" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "onedrive", message: "OneDrive item not found" };
  }
  let data = null;
  try {
    if (resp.status >= 200 && resp.status < 300) {
      data = JSON.parse(resp.body || "{}");
    }
  } catch (_) {
    data = null;
  }

  if (!data && /onedrive\.live\.com/i.test(shareUrl)) {
    return resolvePersonalSpo(inputUrl, shareUrl);
  }
  if (!data) {
    return {
      outcome: "fallback_to_python",
      provider: "onedrive",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=onedrive api_invalid_json",
    };
  }

  const items = collectItems(inputUrl, data, null);
  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "onedrive",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=onedrive no_downloadable_items",
    };
  }
  return { items: items };
}
