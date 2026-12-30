// Sandboxed QuickJS (rquickjs) SwissTransfer resolver (v1 /d/ and v2 /dl/).
function resolveV2(inputUrl, linkUuid) {
  const endpoint = "https://www.swisstransfer.com/api/1/links/" + linkUuid + "?with=transfer";
  const resp = http.get(endpoint, {
    headers: {
      Accept: "application/json",
      Referer: "https://www.swisstransfer.com/dl/" + linkUuid,
      Origin: "https://www.swisstransfer.com",
    },
  });
  if (resp.status === 401 || resp.status === 403) {
    return {
      outcome: "needs_user",
      provider: "swisstransfer",
      kind: "password",
      message: "SwissTransfer password required",
      details: { url: inputUrl },
    };
  }
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link not found or expired" };
  }
  if (resp.status === 429 || resp.status === 509) {
    return { outcome: "rate_limited", provider: "swisstransfer", message: "SwissTransfer rate limited" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "swisstransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=swisstransfer api_v2_http_" + resp.status,
    };
  }

  let payload = {};
  try {
    payload = JSON.parse(resp.body || "{}");
  } catch (_) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link not found or expired" };
  }

  const data = (payload.data && typeof payload.data === "object") ? payload.data : payload;
  const transfer = (data.transfer && typeof data.transfer === "object") ? data.transfer : data;
  const rawFiles = Array.isArray(transfer.files) ? transfer.files : [];

  if (data.need_password || transfer.need_password || (data.is_protected && !rawFiles.length)) {
    return {
      outcome: "needs_user",
      provider: "swisstransfer",
      kind: "password",
      message: "SwissTransfer password required",
      details: { url: inputUrl },
    };
  }
  if (!rawFiles.length) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link contains no files" };
  }

  const items = [];
  for (let i = 0; i < rawFiles.length; i++) {
    const f = rawFiles[i];
    if (!f || typeof f !== "object") continue;
    const fileId = String(f.id || f.uuid || f.UUID || "");
    if (!fileId) continue;

    const dlResp = http.get(
      "https://www.swisstransfer.com/api/1/links/" + linkUuid + "/files/" + fileId,
      {
        headers: {
          Accept: "application/json",
          Referer: "https://www.swisstransfer.com/dl/" + linkUuid,
          Origin: "https://www.swisstransfer.com",
        },
      }
    );
    if (dlResp.status === 401 || dlResp.status === 403) {
      return {
        outcome: "needs_user",
        provider: "swisstransfer",
        kind: "password",
        message: "SwissTransfer password required",
        details: { url: inputUrl },
      };
    }
    if (dlResp.status < 200 || dlResp.status >= 300) continue;

    let dlPayload = {};
    try {
      dlPayload = JSON.parse(dlResp.body || "{}");
    } catch (_) {
      continue;
    }
    const directUrl = (dlPayload.data && dlPayload.data.url) || dlPayload.url || null;
    if (!directUrl) continue;

    const rel = String(f.path || f.fileName || f.name || fileId).replace(/\\/g, "/").replace(/^\/+/, "");
    const parts = rel.split("/");
    const fname = parts[parts.length - 1] || fileId;
    const sz = typeof f.size === "number" ? f.size :
      (typeof f.fileSizeInBytes === "number" ? f.fileSizeInBytes : null);

    items.push({
      source_url: inputUrl,
      direct_url: directUrl,
      filename: fname,
      size: sz,
      accept_ranges: true,
      item_id: fileId,
      relative_path: rel,
    });
  }

  if (!items.length) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link contains no downloadable files" };
  }
  return { items: items };
}

function resolve(inputUrl) {
  const mV2 = inputUrl.match(/\/dl\/([0-9a-fA-F-]{8,})(?:\/|$|\?|#)/);
  if (mV2) {
    return resolveV2(inputUrl, mV2[1]);
  }

  const m = inputUrl.match(/\/d\/([0-9a-fA-F-]{8,})(?:\/|$|\?|#)/);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "swisstransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=swisstransfer invalid_url",
    };
  }
  const linkUuid = m[1];
  const endpoint = "https://www.swisstransfer.com/api/links/" + linkUuid;
  const resp = http.get(endpoint, {
    headers: {
      Accept: "application/json",
      Referer: "https://www.swisstransfer.com/d/" + linkUuid,
      Origin: "https://www.swisstransfer.com",
    },
  });
  if (resp.status === 401 || resp.status === 403) {
    return {
      outcome: "needs_user",
      provider: "swisstransfer",
      kind: "password",
      message: "SwissTransfer password required",
      details: { url: inputUrl },
    };
  }
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link not found or expired" };
  }
  if (resp.status === 429 || resp.status === 509) {
    return { outcome: "rate_limited", provider: "swisstransfer", message: "SwissTransfer rate limited" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "swisstransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=swisstransfer api_http_" + resp.status,
    };
  }

  const payload = JSON.parse(resp.body || "{}");
  const data = (payload.data && typeof payload.data === "object") ? payload.data : payload;
  const kind = String(payload.type || data.type || "").toLowerCase();
  const container = (data.container && typeof data.container === "object") ? data.container : {};
  const rawFiles = Array.isArray(container.files) ? container.files : (Array.isArray(data.files) ? data.files : []);

  if (kind === "need_password" || (data.isProtected && !rawFiles.length)) {
    return {
      outcome: "needs_user",
      provider: "swisstransfer",
      kind: "password",
      message: "SwissTransfer password required",
      details: { url: inputUrl },
    };
  }
  if (kind === "expired" || kind === "deleted" || kind === "not_found" || data.downloadCounterCredit === 0) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link expired or deleted" };
  }

  const dlHost = String(data.downloadHost || "www.swisstransfer.com").trim();
  const items = [];
  for (let i = 0; i < rawFiles.length; i++) {
    const f = rawFiles[i];
    if (!f || typeof f !== "object") continue;
    const fileUuid = String(f.UUID || f.uuid || ("file-" + (i + 1)));
    const rel = String(f.fileName || f.name || fileUuid).replace(/\\/g, "/").replace(/^\/+/, "");
    const parts = rel.split("/");
    const fname = parts[parts.length - 1] || fileUuid;
    const sz = typeof f.fileSizeInBytes === "number" ? f.fileSizeInBytes :
      (typeof f.size === "number" ? f.size : null);
    items.push({
      source_url: inputUrl,
      direct_url: "https://" + dlHost + "/api/download/" + linkUuid + "/" + fileUuid,
      filename: fname,
      size: sz,
      accept_ranges: true,
      item_id: fileUuid,
      relative_path: rel,
    });
  }
  if (!items.length) {
    return { outcome: "not_found", provider: "swisstransfer", message: "SwissTransfer link contains no files" };
  }
  return { items: items };
}
