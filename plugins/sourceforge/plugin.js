// Sandboxed QuickJS (rquickjs) SourceForge resolver.
function parseCdFilename(cd) {
  if (!cd) return null;
  let m = cd.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)/i);
  if (m) {
    try { return decodeURIComponent(m[1].trim().replace(/^["']|["']$/g, "")); } catch (_) {}
  }
  m = cd.match(/filename\s*=\s*"([^"]+)"/i) || cd.match(/filename\s*=\s*([^;\r\n]+)/i);
  return m ? m[1].trim().replace(/^["']|["']$/g, "") : null;
}

function parseTotalSize(hdrs) {
  const cr = hdrs["content-range"] || "";
  const m = cr.match(/\/(\d+)\s*$/);
  if (m) return parseInt(m[1], 10);
  const cl = hdrs["content-length"] || "";
  return /^\d+$/.test(cl) ? parseInt(cl, 10) : null;
}

function resolve(inputUrl) {
  const urlM = inputUrl.match(/^https?:\/\/([^/]+)(\/[^?#]*)?/i);
  if (!urlM) {
    return {
      outcome: "fallback_to_python",
      provider: "sourceforge",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=sourceforge invalid_url",
    };
  }
  const host = urlM[1].toLowerCase();
  const path = urlM[2] || "";
  let target = null;
  let fallbackName = "download.bin";

  if (host === "downloads.sourceforge.net") {
    const m = path.match(/^\/project\/([^/]+)\/(.+)$/);
    if (m) {
      const rel = m[2].replace(/\/+$/, "");
      target = "https://downloads.sourceforge.net/project/" + m[1] + "/" + rel;
      const parts = rel.split("/");
      try { fallbackName = decodeURIComponent(parts[parts.length - 1]); } catch (_) { fallbackName = parts[parts.length - 1]; }
    }
  } else {
    const m = path.match(/^\/projects\/([^/]+)\/files\/(.+?)\/download\/?$/);
    if (m) {
      const project = m[1];
      const rel = m[2].replace(/^\/+|\/+$/g, "");
      if (!rel || rel.toLowerCase() === "latest") {
        target = "https://sourceforge.net/projects/" + project + "/files/latest/download";
        fallbackName = project + ".bin";
      } else {
        target = "https://downloads.sourceforge.net/project/" + project + "/" + rel;
        const parts = rel.split("/");
        try { fallbackName = decodeURIComponent(parts[parts.length - 1]); } catch (_) { fallbackName = parts[parts.length - 1]; }
      }
    }
  }

  if (!target) {
    return {
      outcome: "fallback_to_python",
      provider: "sourceforge",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=sourceforge unsupported_url_shape",
    };
  }

  const cliUa = "curl/8.7.1";
  const resp = http.get(target, {
    headers: { "User-Agent": cliUa, Accept: "*/*", Range: "bytes=0-511" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "sourceforge", message: "SourceForge file not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "sourceforge", message: "SourceForge rate limited" };
  }
  if (resp.status >= 400) {
    return {
      outcome: "fallback_to_python",
      provider: "sourceforge",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=sourceforge probe_http_" + resp.status,
    };
  }

  const hdrs = resp.headers || {};
  const ctype = String(hdrs["content-type"] || "").toLowerCase();
  if (ctype.indexOf("text/html") !== -1) {
    return {
      outcome: "fallback_to_python",
      provider: "sourceforge",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=sourceforge html_response",
    };
  }
  const finalUrl = resp.url || target;
  let fname = parseCdFilename(hdrs["content-disposition"]);
  if (!fname) {
    const clean = finalUrl.split("?")[0].split("#")[0];
    const segs = clean.split("/").filter(Boolean);
    let leaf = segs.length ? segs[segs.length - 1] : "";
    try { leaf = decodeURIComponent(leaf); } catch (_) {}
    fname = leaf.indexOf(".") !== -1 ? leaf : fallbackName;
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: finalUrl,
      filename: fname || fallbackName,
      size: parseTotalSize(hdrs),
      headers: { "User-Agent": cliUa },
      accept_ranges: true,
    }],
  };
}
