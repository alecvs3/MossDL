// Sandboxed QuickJS (rquickjs) Filemail resolver.
function extractTransferId(u) {
  const m = String(u || "").match(/\/(?:d|t)\/([A-Za-z0-9_-]{4,})(?:\/|$|\?|#)/i);
  if (m) return m[1];
  const qm = String(u || "").match(/[?&]transferid=([^&#]+)/i);
  return qm ? decodeURIComponent(qm[1]).trim() : null;
}

function resolve(inputUrl) {
  let transferId = extractTransferId(inputUrl);
  if (!transferId && /^https?:\/\/fil\.email\//i.test(inputUrl)) {
    const r = http.get(inputUrl);
    if (r.status === 404 || r.status === 410) {
      return { outcome: "not_found", provider: "filemail", message: "Filemail short link not found" };
    }
    transferId = extractTransferId(r.url || "");
  }
  if (!transferId) {
    return {
      outcome: "fallback_to_python",
      provider: "filemail",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=filemail missing_transfer_id",
    };
  }

  const endpoint = "https://www.filemail.com/api/transfer/get?transferid=" + encodeURIComponent(transferId);
  const resp = http.get(endpoint, {
    headers: {
      Accept: "application/json",
      Referer: "https://www.filemail.com/d/" + transferId,
    },
  });
  if (resp.status === 401) {
    return {
      outcome: "needs_user",
      provider: "filemail",
      kind: "password",
      message: "Filemail password required",
      details: { url: inputUrl },
    };
  }
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "filemail", message: "Filemail transfer not found or expired" };
  }
  if (resp.status === 429 || resp.status === 509) {
    return { outcome: "rate_limited", provider: "filemail", message: "Filemail rate limited" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "filemail",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=filemail api_http_" + resp.status,
    };
  }

  const payload = JSON.parse(resp.body || "{}");
  const transfer = (payload.transfer && typeof payload.transfer === "object") ? payload.transfer : payload;
  if (transfer.passwordprotected && !(Array.isArray(transfer.files) && transfer.files.length)) {
    return {
      outcome: "needs_user",
      provider: "filemail",
      kind: "password",
      message: "Filemail password required",
      details: { url: inputUrl },
    };
  }
  if (transfer.expired || transfer.deleted) {
    return { outcome: "not_found", provider: "filemail", message: "Filemail transfer expired or deleted" };
  }

  const rawFiles = Array.isArray(transfer.files) ? transfer.files : [];
  const items = [];
  for (let i = 0; i < rawFiles.length; i++) {
    const f = rawFiles[i];
    if (!f || !f.downloadurl) continue;
    const fid = String(f.fileid || f.id || (transferId + "-" + (i + 1)));
    const rel = String(f.filename || f.name || fid).replace(/\\/g, "/").replace(/^\/+/, "");
    const parts = rel.split("/");
    const fname = parts[parts.length - 1] || fid;
    const sz = typeof f.filesize === "number" ? f.filesize :
      (typeof f.size === "number" ? f.size : null);
    items.push({
      source_url: inputUrl,
      direct_url: String(f.downloadurl).trim(),
      filename: fname,
      size: sz,
      accept_ranges: true,
      item_id: fid,
      relative_path: rel,
    });
  }
  if (!items.length) {
    return { outcome: "not_found", provider: "filemail", message: "Filemail transfer contains no files" };
  }
  return { items: items };
}
