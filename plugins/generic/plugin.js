// Sandboxed QuickJS (rquickjs) Generic direct HTTP/HTTPS URL resolver.
function filenameFromHeaders(hdrs, fallbackUrl) {
  const cd = hdrs && hdrs["content-disposition"];
  if (cd) {
    const utf8M = cd.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)/i);
    if (utf8M) {
      try { return decodeURIComponent(utf8M[1].trim().replace(/^["']|["']$/g, "")); } catch (_) {}
    }
    const plainM = cd.match(/filename\s*=\s*"?([^";\r\n]+)"?/i);
    if (plainM && plainM[1].trim()) return plainM[1].trim();
  }
  const clean = String(fallbackUrl || "").split("?")[0].split("#")[0];
  const seg = clean.split("/").pop();
  if (seg) {
    try { return decodeURIComponent(seg); } catch (_) { return seg; }
  }
  return "download.bin";
}

function resolve(inputUrl) {
  const resp = http.head(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "generic", message: "URL returned HTTP " + resp.status };
  }
  const finalUrl = resp.url || inputUrl;
  const hdrs = resp.headers || {};
  const cl = hdrs["content-length"];
  const size = (cl && /^\d+$/.test(cl)) ? parseInt(cl, 10) : null;
  const acceptRanges = String(hdrs["accept-ranges"] || "").toLowerCase() !== "none";
  const filename = filenameFromHeaders(hdrs, finalUrl);

  return {
    items: [{
      source_url: inputUrl,
      direct_url: finalUrl,
      filename: filename,
      size: size,
      accept_ranges: acceptRanges,
    }],
  };
}
