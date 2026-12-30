// Sandboxed QuickJS (rquickjs) TransferNow resolver.
function extractTransferId(inputUrl, finalUrl) {
  const m1 = String(inputUrl || "").match(/\/(?:[a-z]{2}\/)?dl\/([A-Za-z0-9_-]+)/i);
  if (m1) return m1[1];
  const m2 = String(finalUrl || "").match(/[?&]utm_source=([A-Za-z0-9_-]+)/i);
  if (m2) return m2[1];
  return null;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "transfernow", message: "TransferNow transfer not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  // Path 1: Legacy __NEXT_DATA__ SSR payload (VCR compatibility)
  const nextEl = html.selectOne(body, "script#__NEXT_DATA__");
  let data = null;
  if (nextEl && nextEl.text) {
    try {
      data = JSON.parse(nextEl.text);
    } catch (_) {}
  }

  const items = [];
  const files =
    (data && data.props && data.props.files) ||
    (data && data.props && data.props.pageProps && data.props.pageProps.files) ||
    (data && data.props && data.props.pageProps && data.props.pageProps.transfer && data.props.pageProps.transfer.files) ||
    [];

  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    if (!f) continue;
    const dl = f.downloadUrl || f.url || f.link;
    if (!dl) continue;
    items.push({
      source_url: inputUrl,
      direct_url: url.resolve(finalUrl, dl),
      filename: f.name || f.filename || ("file_" + (i + 1) + ".bin"),
      size: typeof f.size === "number" ? f.size : null,
      headers: { Referer: finalUrl },
      accept_ranges: true,
      item_id: f.id != null ? String(f.id) : null,
    });
  }

  if (items.length > 0) {
    return { items: items };
  }

  // Path 2: Live TransferNow Next.js App Router public downloads API
  const transferId = extractTransferId(inputUrl, finalUrl);
  if (transferId) {
    const metaUrl = "https://www.transfernow.net/api/transfer/downloads/metadata?transferId=" + encodeURIComponent(transferId);
    const metaResp = http.get(metaUrl, {
      headers: {
        Accept: "application/json",
        Referer: finalUrl,
      },
    });
    if (metaResp.status === 404 || metaResp.status === 410) {
      return { outcome: "not_found", provider: "transfernow", message: "TransferNow transfer not found or expired" };
    }
    if (metaResp.status === 429 || metaResp.status === 509) {
      return { outcome: "rate_limited", provider: "transfernow", message: "TransferNow rate limited" };
    }
    if (metaResp.status >= 200 && metaResp.status < 300) {
      let meta = null;
      try {
        meta = JSON.parse(metaResp.body || "{}");
      } catch (_) {}

      if (meta && typeof meta === "object") {
        const status = String(meta.status || "").toUpperCase();
        if (status === "EXPIRED" || status === "DELETED" || status === "NOT_FOUND") {
          return { outcome: "not_found", provider: "transfernow", message: "TransferNow transfer expired or deleted" };
        }
        if (meta.needPassword) {
          return {
            outcome: "needs_user",
            provider: "transfernow",
            kind: "password",
            message: "TransferNow transfer requires a password",
            details: { url: inputUrl, host: "transfernow.net" },
          };
        }
        const metaFiles = Array.isArray(meta.files) ? meta.files : [];
        for (let i = 0; i < metaFiles.length; i++) {
          const f = metaFiles[i];
          if (!f || !f.id) continue;
          const linkUrl =
            "https://www.transfernow.net/api/transfer/downloads/link?transferId=" +
            encodeURIComponent(transferId) +
            "&preview=false&fileId=" +
            encodeURIComponent(String(f.id));
          const linkResp = http.get(linkUrl, {
            headers: {
              Accept: "application/json",
              Referer: finalUrl,
            },
          });
          if (linkResp.status === 401 || linkResp.status === 403) {
            return {
              outcome: "needs_user",
              provider: "transfernow",
              kind: "password",
              message: "TransferNow file requires authentication or password",
              details: { url: inputUrl, host: "transfernow.net" },
            };
          }
          if (linkResp.status < 200 || linkResp.status >= 300) continue;
          let linkData = null;
          try {
            linkData = JSON.parse(linkResp.body || "{}");
          } catch (_) {}
          const direct = linkData && (linkData.url || linkData.downloadUrl);
          if (!direct) continue;
          items.push({
            source_url: inputUrl,
            direct_url: direct,
            filename: f.name || f.filename || ("file_" + (i + 1) + ".bin"),
            size: typeof f.size === "number" ? f.size : null,
            headers: { Referer: "https://www.transfernow.net/" },
            accept_ranges: true,
            item_id: String(f.id),
          });
        }
      }
    }
  }

  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "transfernow",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=transfernow no_files_in_next_data",
    };
  }
  return { items: items };
}
