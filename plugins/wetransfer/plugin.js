// Sandboxed QuickJS (rquickjs) WeTransfer resolver.
function resolve(inputUrl) {
  let targetUrl = inputUrl;
  if (/^https?:\/\/(?:www\.)?we\.tl\//i.test(targetUrl)) {
    const r = http.get(targetUrl);
    if (r.status === 404 || r.status === 410) {
      return { outcome: "not_found", provider: "wetransfer", message: "WeTransfer link not found" };
    }
    targetUrl = r.url || targetUrl;
  }

  const pathM = targetUrl.match(/^https?:\/\/[^/]+(\/[^?#]*)/i);
  const path = pathM ? pathM[1] : "";
  const parts = path.split("/").filter(Boolean);
  if (parts.length < 3 || parts[0] !== "downloads") {
    return {
      outcome: "fallback_to_python",
      provider: "wetransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=wetransfer unsupported_url_shape",
    };
  }

  const fileId = parts[1];
  const securityHash = parts[parts.length - 1];
  const recipientId = parts.length >= 4 ? parts[2] : null;
  const payload = { intent: "entire_transfer", security_hash: securityHash };
  if (recipientId) payload.recipient_id = recipientId;

  const apiUrl = "https://wetransfer.com/api/v4/transfers/" + fileId + "/download";
  const resp = http.post(apiUrl, {
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(payload),
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "wetransfer", message: "WeTransfer transfer not found or expired" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "wetransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=wetransfer api_http_" + resp.status,
    };
  }

  const data = JSON.parse(resp.body || "{}");
  const direct = data.direct_link;
  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "wetransfer",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=wetransfer missing_direct_link",
    };
  }
  const segs = direct.split("?")[0].split("/").filter(Boolean);
  let fname = segs.length ? segs[segs.length - 1] : ("wetransfer-" + fileId + ".zip");
  try { fname = decodeURIComponent(fname); } catch (_) {}

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      accept_ranges: true,
      item_id: fileId,
    }],
  };
}
